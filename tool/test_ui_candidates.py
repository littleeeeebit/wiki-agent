"""`[화면 개선]` candidates (`docs/plans/ui-improve/0-overview.md`, steps 2 and 8): the concept and candidate blocks,
the reference pages shot, the kept check, and two concepts built, committed on their own branches, shot and
repaired until nothing they must keep is lost."""

import json
import re
import subprocess
import sys
import threading
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest

from main import query, ui_candidates, ui_improve, ui_refine, ui_verification
from test_main import _repo, client, no_machine_settings  # noqa: F401 — the fixture is autouse
from test_ui_improve import PAGE, SERVE
from test_oneshot_look import BUILD_ERROR
from http_fixture import serving


def concepts(text: str) -> str:
    """The concept turn's block, for the screens its first line names, with `ui_candidates.CONCEPTS` concepts."""

    names = re.findall(r"`(\w+)` at `", text.split("\n", 1)[0])
    return "```ui-concepts\n" + json.dumps({
        "purposes": [{"screen": n, "purpose": f"{n}: find an order"} for n in names], "hold": "#222 on white",
        "label": "l", "concepts": [{"name": f"c{k}", "label": "l", "line": f"line {k}", "pc": "two panes",
                                    "phone": "one column", "references": [{"url": f"https://example.com/{k}", "take": "t"}]}
                                   for k in range(1, ui_candidates.CONCEPTS + 1)]}) + "\n```"


def unshot(w, found, folder):
    """`ui_candidates.referenced` with no outside site opened: every reference keeps no pictures."""

    return [{**c, "references": [{**r, "shots": {}} for r in c["references"]]} for c in found]


def test_two_concepts_differ_hold_the_purposes_and_a_candidate_answers_known_findings():
    one = {"name": "Split", "label": "l", "line": "list beside detail", "pc": "p", "phone": "f",
           "references": [{"url": "https://example.com/a", "take": "the split"}]}
    good = {"purposes": [{"screen": "Home", "purpose": "find an order"}], "hold": "", "label": "l",
            "concepts": [one, {**one, "name": "Feed"}]}
    got = ui_candidates.concept_shape(good, ["Home"])
    marked = {**good, "marks": {"1": "hide"}}
    actions = [{"id": 1}]
    assert ui_candidates.concept_shape(marked, ["Home"], actions) == marked
    explained = {**marked, "mark_reasons": {"1": "Rarely used"}}
    assert ui_candidates.concept_shape(explained, ["Home"], actions) == explained
    assert ui_candidates.concept_shape({**marked, "mark_reasons": None}, ["Home"], actions) == marked
    reasons = {1: "  Rarely used  ", "2": "  "}
    assert ui_candidates.concept_shape({**marked, "mark_reasons": reasons}, ["Home"], actions) == explained
    trimmed = ui_candidates.concept_shape({**marked, "mark_reasons": {1: " " + "x" * 100}}, ["Home"], actions)
    assert trimmed["mark_reasons"] == {"1": "x" * 100}
    with pytest.raises(ValueError, match="marks.1") as invalid:
        ui_candidates.concept_shape({**explained, "marks": {}}, ["Home"], actions)
    assert "mark_reasons" not in str(invalid.value)
    for reasons in ([], {"2": "Unknown"}, {"1": 3}, {"1": "x" * 101}):
        with pytest.raises(ValueError, match="mark_reasons"):
            ui_candidates.concept_shape({**marked, "mark_reasons": reasons}, ["Home"], actions)
    assert [c["name"] for c in got["concepts"]] == ["Split", "Feed"] and got["purposes"][0]["purpose"] == "find an order"
    for bad in ({**good, "concepts": [one]}, {**good, "concepts": [one, one]},   # two, and different
                {**good, "purposes": []}, {**good, "label": ""},
                {**good, "concepts": [one, {**one, "name": "Feed", "references": None}]},
                {**good, "concepts": [one, {**one, "name": "Feed", "references": [{"url": "file:///x", "take": "t"}]}]},
                {**good, "concepts": [one, {**one, "name": "Feed", "phone": ""}]}):   # each says its phone layout
        with pytest.raises(ValueError):
            ui_candidates.concept_shape(bad, ["Home"])
    assert ui_candidates.depth_of("restyle") == "recompose" and ui_candidates.depth_of("full") == "fresh"


def test_direction_keeps_multi_screen_layouts_and_tells_the_model_the_same_limits():
    screens = [{"name": f"Page{i}", "path": "/", "findings": []} for i in range(10)]
    prompt = ui_candidates.concept_text(screens, "recompose")
    assert all(s in prompt for s in ("`pc` 8000", "`phone` 8000", "`hold` 6000", "`label` 90"))
    block = ui_candidates.refactor.fenced("ui-concepts", concepts(prompt))
    block["hold"] = "h" * 1402
    for c, (pc, phone) in zip(block["concepts"], [(4378, 3404), (4553, 3508)]):
        c.update(pc="p" * pc, phone="f" * phone)
    names = [s["name"] for s in screens]
    assert ui_candidates.concept_shape(block, names) == block


def test_concept_art_fields_are_optional_bounded_and_follow_the_locked_direction():
    screens = [dict(name="Home", path="/", findings=[])]
    for depth in ("polish", "recompose", "fresh"):
        prompt = ui_candidates.concept_text(screens, depth)
        for key, limit in ui_candidates.ART_FIELDS.items():
            assert (f'"{key}"' in prompt and f"`{key}` {limit}" in prompt) == (depth != "polish")
    block = ui_candidates.refactor.fenced("ui-concepts", concepts(prompt))
    first, second = block["concepts"]
    assert ui_candidates.concept_shape(block, ["Home"]) == block
    first.update(surface_mode="  OPERATE ", protagonist_action="Enter any order. Keep presets quiet.",
                 aesthetic_thesis="Typeset like a printed receipt.")
    second.update(surface_mode="", protagonist_action=None)
    parsed, legacy = ui_candidates.concept_shape(block, ["Home"])["concepts"]
    assert parsed["surface_mode"] == "operate" and not ui_candidates.ART_FIELDS.keys() & legacy.keys()
    for fields in ({}, dict(studio=dict(direction="Paper"), state="revise", mockups={"Home": "old.html"})):
        goal = ui_candidates.aim(dict(concept=parsed, **fields))
        for key in ui_candidates.ART_FIELDS:
            assert f"{key.replace('_', ' ').capitalize()}: {parsed[key]}" in goal
    for key, invalid in (("surface_mode", "dashboard"), ("surface_mode", 1), ("protagonist_action", "x" * 301),
                         ("aesthetic_thesis", "x" * 301)):
        bad = dict(block, concepts=[{**first, key: invalid}, second])
        with pytest.raises(ValueError, match=key):
            ui_candidates.concept_shape(bad, ["Home"])


def test_direction_names_all_violations_in_one_repair(tmp_path, monkeypatch):
    good = concepts("`Home` at `/`")
    block = ui_candidates.refactor.fenced("ui-concepts", good)
    block["hold"] = "h" * 601
    block["concepts"][0].update(pc="p" * 801, phone="f" * 802)
    block["concepts"][1].update(pc=" ", phone=None, label="l" * 91)
    turn = Mock(side_effect=["```ui-concepts\n" + json.dumps(block) + "\n```", good])
    monkeypatch.setattr(ui_candidates.refactor, "turn", turn)
    got = ui_improve.asked(SimpleNamespace(), {}, "identity", "request", "ui-concepts",
                           lambda v: ui_candidates.concept_shape(v, ["Home"]), where=tmp_path)
    assert turn.call_count == 2 and got["concepts"][0]["phone"] == "one column"
    reason = turn.call_args.args[2].split("The refused block")[0]
    assert all(f"`{field}`" in reason for field in ("hold", "1.pc", "1.phone", "2.pc", "2.phone", "2.label"))
    assert "801" in reason and "802" in reason and "800" in reason


def test_mockup_parser_requires_complete_screens_and_unique_patch_targets():
    parse = ui_candidates.mockup_blocks
    old = '<!doctype html><html><body><button id="save">Save</button></body></html>'
    assert parse(f"```ui-mockup\n{old}\n```", ["Home"]) == {"Home": old}
    patch_text = '```ui-patch:Home\n[{"target":"Save</button>","replacement":"Send</button>"}]\n```'
    assert "Send</button>" in parse(patch_text, ["Home"], {"Home": old})["Home"]
    for bad, names, previous in [("", ["Home"], None), ("```ui-mockup\nx\n```", ["Home"], None),
                                  (f"```ui-mockup\n{old}\n```", ["Home", "Other"], None),
                                  (patch_text, ["Home"], None), (patch_text, ["Home"], {"Home": "<html></html>"}),
                                  ('```ui-patch\n[{"target":"", "replacement":"x"}]\n```', ["Home"], {"Home": old}),
                                  ('```ui-patch\nnot JSON\n```', ["Home"], {"Home": old})]:
        with pytest.raises(ValueError):
            parse(bad, names, previous)


def test_mockup_parser_partial_allows_subset_and_rejects_empty():
    parse = ui_candidates.mockup_blocks
    old = '<!doctype html><html><body><button id="save">Save</button></body></html>'
    patch_text = '```ui-patch:Home\n[{"target":"Save</button>","replacement":"Send</button>"}]\n```'
    got = parse(patch_text, ["Home", "Other"], {"Home": old, "Other": old}, partial=True)
    assert list(got) == ["Home"] and "Send</button>" in got["Home"]
    with pytest.raises(ValueError, match="Missing ui-mockup blocks: Home, Other"):
        parse("", ["Home", "Other"], {"Home": old, "Other": old}, partial=True)
    with pytest.raises(ValueError, match="Unknown or repeated"):
        parse(f"```ui-mockup:Missing\n{old}\n```", ["Home", "Other"], {"Home": old, "Other": old}, partial=True)
    with pytest.raises(ValueError, match="Missing ui-mockup blocks: Other"):
        parse(patch_text, ["Home", "Other"], {"Home": old, "Other": old}, partial=False)


@pytest.fixture
def mockup_run(tmp_path, monkeypatch):
    from main import ui_mockups, ui_adopt, ui_variants

    repo = _repo(tmp_path)
    head = ui_candidates.refactor.git(repo, "rev-parse", "HEAD")
    screens = [{"name": name, "path": f"/{name.lower()}", "findings": [],
                "shots": {str(w): str(tmp_path / f"{name}-{w}.png") for w in ui_improve.SEEN}} for name in ("Home", "Other")]
    run = {"id": "mockup-001", "base": head, "created": 0, "phase": "build", "state": "running",
           "role": {"model": "opus", "effort": "high"}, "spent": {"seconds": 0.0, "calls": 0, "tokens": 0, "unknown": False},
           "screens": screens, "candidates": {"screens": [s["name"] for s in screens], "depth": "recompose",
                                               "identity": "orders", "items": [
                                                   {"id": n, "preset": "layout", "state": "queued", "repairs": 0}
                                                   for n in (1, 2)]}}
    monkeypatch.setattr(ui_improve, "RUNS", tmp_path / "mockups")
    monkeypatch.setattr(ui_mockups, "worktree_home", lambda r: tmp_path / "bare")
    for module in (ui_candidates, ui_adopt, ui_variants, ui_mockups):
        monkeypatch.setattr(module, "current_repo", lambda: repo)
    monkeypatch.setattr(ui_improve, "launch", Mock())
    ui_improve.improvement.atomic(ui_improve.file_of(repo.name, run["id"]), run)
    ui_improve.improvement.atomic(ui_improve.folder_of(repo.name, run["id"]) / "kept.json", {
        s["name"]: {str(w): {} for w in ui_improve.WIDTHS} for s in screens})
    return repo, run, ui_improve.Worker(repo, run)


MOCK_HTML = ('<!doctype html><html><head><meta charset="utf-8"><style>body{margin:0}button{min-height:44px}</style>'
             '</head><body><h1>Orders</h1><button data-testid="save">Save</button></body></html>')


def mockup_reply(names, html=MOCK_HTML):
    return "\n".join(f"```ui-mockup:{name}\n{html}\n```" for name in names) + (
        '\n```ui-candidate\n{"label":"Clear orders","summary":"Clear grouping","answers":[],"folded":[]}\n```')


def test_html_candidates_overlap_after_polish_without_installs_or_app_launches(mockup_run):
    from main import ui_mockups

    repo, run, worker = mockup_run
    barrier = threading.Barrier(2)
    def turn(child, run, text, system, where, images=(), **options):
        assert not options["write"]
        if child.phase == "studio:keystone" and "Candidate 2." in text or (
                child.phase == "studio:fanout" and "Candidate 1." in text):
            barrier.wait(timeout=30)
        child.budget.call()
        child.budget.charge({"input_tokens": 5, "output_tokens": 7})
        return mockup_reply(["Other" if "Design only Other " in text else "Home"])
    with patch.object(ui_candidates.refactor, "turn", side_effect=turn), \
         patch.object(ui_improve, "installed", side_effect=AssertionError("No install copying")), \
         patch.object(ui_improve, "opened", side_effect=AssertionError("No real app")), \
         patch.object(ui_mockups.ui_mockup_audit, "optional_impeccable_detect", return_value=[]):
        saved = ui_candidates.built(worker, run)
    assert worker.budget.used["calls"] == 10 and worker.budget.used["tokens"] == 120
    assert saved["spent"]["calls"] == 10 and saved["spent"]["tokens"] == 120
    assert not list((repo.parent / "bare").glob("ui-mock-*"))
    assert not any("ui-improve/" in b for b in ui_candidates.refactor.git(repo, "branch", "--list").splitlines())
    for item in saved["candidates"]["items"]:
        assert item["state"] == "done" and "commit" not in item and item["files"] == []
        assert set(item["shots"]) == {"1920", "375"}
        for width, height in ((1920, 1080), (375, 812)):
            picture = ui_improve.Path(item["shots"][str(width)])
            assert ui_refine.size_of(picture) == (width, height)
            assert picture.with_suffix(".boxes.json").is_file()
        assert item["studio"]["repaired"] and item["findings"]
        assert ui_mockups.read_mockups(item) == {"Home": MOCK_HTML, "Other": MOCK_HTML}


def test_mockup_revisions_are_localized_and_restore_and_drop_are_instant(mockup_run):
    from main import ui_mockups, ui_adopt

    repo, run, worker = mockup_run
    item = {**run["candidates"]["items"][0], "summary": "initial", "label": "l", "answers": [], "folded": []}
    _, item = ui_mockups.save_round(worker, run, item, {"Home": MOCK_HTML, "Other": MOCK_HTML})
    untouched = item["views"]["Other"]["shots"]
    run = ui_improve.update(repo.name, run["id"], state="done")
    ui_candidates.revise(run["id"], 1, ui_candidates.Revision(targets=[ui_refine.Target(
        tag="button", selector="[data-testid=save]", screen="Home", note="Send")]))
    revision = ui_improve.load(repo.name, run["id"])
    def turn(w, run, text, system, where, images=(), **options):
        assert options["write"] is False and options["tools"] == "" and options["effort"] == "low" and MOCK_HTML in text
        assert images == ()
        assert "Current screen `Other`" not in text
        return ('```ui-patch:Home\n[{"target":"Save</button>","replacement":"Send</button>"}]\n```\n'
                '```ui-candidate\n{"label":"Send","summary":"Send button","answers":[],"folded":[]}\n```')
    # Only this item is pending; the fixture's second queued candidate is unrelated to this revision.
    ui_improve.update(repo.name, run["id"], candidates={**revision["candidates"], "items": revision["candidates"]["items"][:1]})
    with patch.object(ui_candidates.refactor, "turn", side_effect=turn):
        saved = ui_candidates.built(worker, ui_improve.load(repo.name, run["id"]))
    item = saved["candidates"]["items"][0]
    assert item["views"]["Other"]["shots"] == untouched
    assert "Send</button>" in ui_mockups.read_mockups(item)["Home"]
    ui_improve.update(repo.name, run["id"], state="done")
    ui_improve.launch.reset_mock()
    restored = ui_adopt.restore(run["id"], 1, ui_adopt.Back(round=0))["candidates"]["items"][0]
    assert restored["rounds"][-1]["n"] == 2 and ui_mockups.read_mockups(restored)["Home"] == MOCK_HTML
    ui_improve.launch.assert_not_called()
    with patch.object(ui_adopt.specs, "sh", side_effect=AssertionError("No git branch")):
        assert ui_adopt.drop(run["id"], 1)["candidates"]["items"][0]["state"] == "dropped"


def test_queued_revision_checks_both_rounds_and_retries_overlapping_patches_together(mockup_run):
    from main import ui_mockups

    repo, run, worker = mockup_run
    group = '<section id="tools"><button id="save">Save</button></section>'
    source = MOCK_HTML.replace('<button data-testid="save">Save</button>', group + "<input>")
    for candidate in run["candidates"]["items"]:
        item = dict(candidate, summary="initial", label="l", answers=[], folded=[])
        run, _ = ui_mockups.save_round(worker, run, item, {"Home": source, "Other": MOCK_HTML})
    ui_improve.update(repo.name, run["id"], state="done")
    parent = dict(tag="section", selector="#tools", screen="Home", note="Move under input", context="visible")
    button = dict(tag="button", selector="#save", screen="Home", context="visible")
    donor = dict(source=2, part="Save", round=0, screen="Home", element=button)
    def submit(round=0, take=donor):
        return ui_candidates.revise(run["id"], 1, ui_candidates.Revision(batch_id="edits", round=round,
            screen="Home", targets=[parent, dict(button, take=take)]))

    for bad in [dict(round=1), dict(take=dict(donor, round=1)), dict(take=dict(donor, screen="Other")),
                dict(take=None), dict(take=dict(donor, source=1))]:
        with pytest.raises(ui_candidates.HTTPException):
            submit(**bad)
    ui_improve.launch.assert_not_called()
    queued = submit()
    ui_improve.launch.assert_called_once()
    turns = []
    def turn(w, run, text, system, where, images, **options):
        turns.append(text)
        assert "candidate 2" in text and "Move under input" in text and "Current screen `Other`" not in text
        assert len(images) == 4
        assert "Home 1920px, Home 375px" in text and "desktop, phone" in text
        patches = [dict(target=group + "<input>", replacement="<input>" + group.replace('id="save"', 'id="save" class="primary"'),
                        requests=[1, 2])]
        if len(turns) == 1:
            patches.append(dict(target="Save", replacement="Submit", requests=[2]))
        return ('```ui-patch:Home\n' + json.dumps(patches) + '\n```\n'
                '```ui-candidate\n{"label":"Moved","summary":"Moved tools","answers":[],"folded":[]}\n```')
    with patch.object(ui_candidates.refactor, "turn", side_effect=turn):
        saved = ui_candidates.built(worker, queued)
    result, untouched = saved["candidates"]["items"]
    assert len(turns) == 2 and "Overlapping" in turns[1]
    assert len(result["rounds"]) == 2 and len(untouched["rounds"]) == 1
    assert result["rounds"][-1]["request"]["batch_id"] == "edits"
    assert '<input><section id="tools"><button id="save" class="primary">' in ui_mockups.read_mockups(result)["Home"]
    assert result["views"]["Other"]["shots"] == result["rounds"][0]["views"]["Other"]["shots"]


def test_stopped_batch_can_be_edited_again_only_before_capture(mockup_run, monkeypatch):
    from main import ui_steps

    repo, run, worker = mockup_run
    monkeypatch.setattr(ui_steps, "current_repo", lambda: repo)
    c = run["candidates"]
    last = dict(n=0, request=None, problems=["existing"])
    item = c["items"][0]
    item.update(state="revise", request=dict(batch_id="pending"), rounds=[last], problems=[])
    c["items"][1].update(state="done")
    ui_improve.update(repo.name, worker.rid, candidates=c, state="stopped", stopped={"reason": "format"})
    with pytest.raises(ui_candidates.HTTPException):
        ui_steps.back(worker.rid, ui_steps.Back(to="edits", batch_id="stale"))
    back = ui_steps.Back(to="edits", batch_id="pending")
    result = ui_steps.back(worker.rid, back)
    restored = result["candidates"]["items"][0]
    assert result["state"] == restored["state"] == "done" and restored["rounds"] == [last]
    assert restored["problems"] == ["existing"] and not restored["request"]
    item["state"] = "built"
    ui_improve.update(repo.name, worker.rid, candidates=c, state="stopped", phase="build", stopped={"reason": "host"})
    with pytest.raises(ui_candidates.HTTPException):
        ui_steps.back(worker.rid, back)


def test_oneshot_revision_uses_named_reference_and_retries_unchanged_html(mockup_run):
    from main import ui_mockups

    repo, run, worker = mockup_run
    reference = MOCK_HTML.replace("Save", "Send")
    item = {**run["candidates"]["items"][0], "studio": {"impeccable_status": "unavailable"}}
    _, item = ui_mockups.save_round(worker, run, item, {"Home": MOCK_HTML, "Other": reference})
    old = "Impeccable 초안 검사 미완료 (unavailable)"
    item["problems"] = [old, "real finding"]
    item["rounds"][0]["problems"] = [old, "real finding"]
    ui_improve.update(repo.name, run["id"], state="done", oneshot={"sentence": "Orders"},
                      candidates={**run["candidates"], "items": [item]})
    saved = ui_improve.load(repo.name, run["id"])["candidates"]["items"][0]
    assert saved["problems"] == saved["rounds"][0]["problems"] == ["real finding"]
    ui_candidates.revise(run["id"], 1, ui_candidates.Revision(screen="Home", scope="current", targets=[
        ui_refine.Target(tag="button", selector="button", screen="Home", note="Match Other")]))
    replies = [mockup_reply(["Home"]), mockup_reply(["Home"], reference)]
    with patch.object(ui_candidates.refactor, "turn", side_effect=replies) as turn:
        result = ui_candidates.built(worker, ui_improve.load(repo.name, run["id"]))
    prompt = turn.call_args_list[0].args[2]
    assert "Read-only reference screen `Other`" in prompt and reference in prompt
    assert "Current screen `Other`" not in prompt and "changed no HTML" in turn.call_args.args[2]
    saved = result["candidates"]["items"][0]
    assert len(saved["rounds"]) == 2 and saved["views"]["Other"]["shots"] == item["views"]["Other"]["shots"]
    assert saved["studio"]["impeccable_status"] == "unavailable"
    assert old not in saved["problems"] and old not in saved["rounds"][-1]["problems"]
    assert ui_mockups.read_mockups(saved)["Home"] == reference


def test_matching_layout_measures_outer_block_even_when_inner_content_matches(tmp_path):
    request = {"screen": "Detail", "targets": [{"text": "Progress\n9 / 24", "note": "Match Desk exactly"}]}
    views = {}
    for name, width in (("Desk", 480), ("Detail", 450)):
        shot = tmp_path / f"{name}.png"
        views[name] = {"shots": {"1920": str(shot)}}
        boxes = [[10, 10, width, 160, "section", "section", "Progress 9 / 24"],
                 [20, 20, 410, 140, "section > div", "div", "Progress 9 / 24"]]
        shot.with_suffix(".boxes.json").write_text(json.dumps(boxes), encoding="utf-8")
    prompt, problems = ui_refine.matching_layout(request, views, {"Detail"})
    assert "section (10, 10, 480, 160)" in prompt and "section (10, 10, 450, 160)" in prompt
    assert len(problems) == 1 and "450×160" in problems[0]["what"]
    assert problems[0]["where"] == "Detail" and problems[0]["rule"] == "requested-size"
    assert ui_refine.matching_layout(request, views, set(views)) == ("", [])
    views["Detail"] = views["Desk"]
    assert ui_refine.matching_layout(request, views, {"Detail"})[1] == []


def test_exact_match_retries_a_real_patch_that_leaves_the_parent_too_small(mockup_run):
    from main import ui_mockups

    repo, run, worker = mockup_run
    original = MOCK_HTML.replace("button{", "button{width:140px;")
    target = original.replace("140px", "220px")
    _, item = ui_mockups.save_round(worker, run, run["candidates"]["items"][0], {"Home": original, "Other": target})
    ui_improve.update(repo.name, run["id"], state="done", oneshot={"sentence": "Orders"},
                      candidates={**run["candidates"], "items": [item]})
    ui_candidates.revise(run["id"], 1, ui_candidates.Revision(screen="Home", scope="current", targets=[
        ui_refine.Target(tag="button", selector="button", text="Save", note="Match Other exactly")]))
    replies = [mockup_reply(["Home"], original.replace("140px", "150px")), mockup_reply(["Home"], target)]
    with patch.object(ui_candidates.refactor, "turn", side_effect=replies) as turn:
        result = ui_candidates.built(worker, ui_improve.load(repo.name, run["id"]))
    assert "The browser measured" in turn.call_args.args[2] and "from 150×" in turn.call_args.args[2]
    saved = result["candidates"]["items"][0]
    assert len(saved["rounds"]) == 2 and ui_mockups.read_mockups(saved)["Home"] == target
    assert not any("크기가" in msg for msg in saved["problems"])


def test_mockup_partial_revision_preserves_untouched_screens_html_and_shots(mockup_run):
    from main import ui_mockups

    repo, run, worker = mockup_run
    item = {**run["candidates"]["items"][0], "summary": "initial", "label": "l", "answers": [], "folded": []}
    _, item = ui_mockups.save_round(worker, run, item, {"Home": MOCK_HTML, "Other": MOCK_HTML})
    untouched = item["views"]["Other"]["shots"]
    ui_improve.update(repo.name, run["id"], state="done")
    ui_candidates.revise(run["id"], 1, ui_candidates.Revision(text="Rename Save on Home", scope="all"))
    revision = ui_improve.load(repo.name, run["id"])
    ui_improve.update(repo.name, run["id"], candidates={**revision["candidates"], "items": revision["candidates"]["items"][:1]})

    def turn(w, run, text, system, where, images=(), **options):
        assert "Current screen `Home`" in text and "Current screen `Other`" in text
        return ('```ui-patch:Home\n[{"target":"Save</button>","replacement":"Send</button>"}]\n```\n'
                '```ui-candidate\n{"label":"Send","summary":"Send button","answers":[],"folded":[]}\n```')

    with patch.object(ui_candidates.refactor, "turn", side_effect=turn):
        saved = ui_candidates.built(worker, ui_improve.load(repo.name, run["id"]))
    item = saved["candidates"]["items"][0]
    assert item["state"] == "done" and len(item["rounds"]) == 2
    assert item["views"]["Other"]["shots"] == untouched
    assert ui_mockups.read_mockups(item)["Other"] == MOCK_HTML
    assert "Send</button>" in ui_mockups.read_mockups(item)["Home"]


def test_partial_revision_preserves_other_screen_folded_supports_built_resume_and_restore(mockup_run):
    from main import ui_adopt, ui_mockups

    repo, run, worker = mockup_run
    home_html = ('<!doctype html><html><body><details><summary data-testid="h-open">Menu</summary>'
                 '<button data-testid="h-act">H</button></details></body></html>')
    other_html = ('<!doctype html><html><body><details><summary data-testid="o-open">Menu</summary>'
                  '<button data-testid="o-act">O</button></details></body></html>')
    run["screens"][0]["composition"] = {"wrong": False, "why": "ok", "actions": [
        {"id": 1, "do": "H act", "keys": ["testid:h-act"]}]}
    run["screens"][1]["composition"] = {"wrong": False, "why": "ok", "actions": [
        {"id": 2, "do": "O act", "keys": ["testid:o-act"]}]}
    run["candidates"]["marks"] = {"1": "hide", "2": "hide"}
    ui_improve.improvement.atomic(ui_improve.file_of(repo.name, run["id"]), run)
    ui_improve.improvement.atomic(ui_improve.folder_of(repo.name, run["id"]) / "kept.json", {
        "Home": {str(w): {"elements": [[["testid:h-act"], False]]} for w in ui_improve.WIDTHS},
        "Other": {str(w): {"elements": [[["testid:o-act"], False]]} for w in ui_improve.WIDTHS}})
    initial_folded = [{"action": 1, "opener": "testid:h-open"}, {"action": 2, "opener": "testid:o-open"}]
    item = {**run["candidates"]["items"][0], "summary": "initial", "label": "l", "answers": [], "folded": initial_folded}
    run, item = ui_mockups.save_round(worker, run, item, {"Home": home_html, "Other": other_html})
    untouched = item["views"]["Other"]["shots"]
    ui_improve.update(repo.name, run["id"], state="done")
    ui_candidates.revise(run["id"], 1, ui_candidates.Revision(text="Update Home opener", scope="all"))
    revision = ui_improve.load(repo.name, run["id"])
    ui_improve.update(repo.name, run["id"], candidates={**revision["candidates"], "items": revision["candidates"]["items"][:1]})

    def turn(w, run, text, system, where, images=(), **options):
        return ('```ui-patch:Home\n[{"target":"data-testid=\\"h-open\\"","replacement":"data-testid=\\"h-open2\\""}]\n```\n'
                '```ui-candidate\n{"label":"Opener","summary":"Renamed Home opener","answers":[],"folded":[{"action":1,"opener":"testid:h-open2"}]}\n```')

    with patch.object(ui_candidates.refactor, "turn", side_effect=turn):
        saved = ui_candidates.built(worker, ui_improve.load(repo.name, run["id"]))
    item = saved["candidates"]["items"][0]
    assert item["state"] == "done" and item["views"]["Other"]["shots"] == untouched
    assert sorted(item["folded"], key=lambda f: f["action"]) == [
        {"action": 1, "opener": "testid:h-open2"}, {"action": 2, "opener": "testid:o-open"}]

    # Resume from `state == "built"` with partial `mockup_screens`
    item = {**item, "state": "built", "mockup_screens": ["Home"]}
    ui_improve.update(repo.name, run["id"], state="running", phase="build",
                      candidates={**saved["candidates"], "items": [item]})
    resumed = ui_candidates.built(worker, ui_improve.load(repo.name, run["id"]))["candidates"]["items"][0]
    assert resumed["state"] == "done" and len(resumed["rounds"]) == 3
    assert resumed["views"]["Other"]["shots"] == untouched
    assert "h-open2" in ui_mockups.read_mockups(resumed)["Home"]

    # Restore back to round 0
    ui_improve.update(repo.name, run["id"], state="done")
    restored = ui_adopt.restore(run["id"], 1, ui_adopt.Back(round=0))["candidates"]["items"][0]
    assert restored["rounds"][-1]["n"] == 3 and restored["folded"] == initial_folded
    assert ui_mockups.read_mockups(restored)["Home"] == home_html


def test_take_with_screen_selects_only_that_screen_and_extracts_only_its_source_and_shots(mockup_run):
    from main import ui_mockups

    repo, run, worker = mockup_run
    first = {**run["candidates"]["items"][0], "summary": "cand 1", "label": "l", "answers": [], "folded": []}
    second = {**run["candidates"]["items"][1], "summary": "cand 2", "label": "l2", "answers": [], "folded": []}
    _, first = ui_mockups.save_round(worker, run, first, {"Home": MOCK_HTML, "Other": MOCK_HTML})
    _, second = ui_mockups.save_round(worker, run, second, {
        "Home": MOCK_HTML.replace("Orders", "Home B"), "Other": MOCK_HTML.replace("Orders", "Other B")})
    ui_improve.update(repo.name, run["id"], state="done", candidates={**run["candidates"], "items": [first, second]})
    with pytest.raises(ui_candidates.HTTPException) as bad:
        ui_candidates.revise(run["id"], 1, ui_candidates.Revision(
            take=ui_refine.Take(source=2, part="header", screen="Missing"), screen="Missing"))
    assert bad.value.status_code == 400
    with pytest.raises(ui_candidates.HTTPException) as bad_fallback:
        ui_refine.take_of(ui_refine.Take(source=2, part="header"), repo, ui_improve.load(repo.name, run["id"]), 1,
                          screen="Missing", scope="current")
    assert bad_fallback.value.status_code == 400
    got = ui_candidates.revise(run["id"], 1, ui_candidates.Revision(
        take=ui_refine.Take(source=2, part="header", screen="Home"), screen="Home", scope="current"))
    item = got["candidates"]["items"][0]
    take = item["request"]["take"]
    assert take["screen"] == "Home"
    assert take["shots"] == [second["views"]["Home"]["shots"][str(w)] for w in ui_improve.SEEN]
    assert "Home B" in take["diff"] and "Other B" not in take["diff"]
    assert ui_mockups.selected(got["screens"], item) == [got["screens"][0]]
    assert "on screen `Home`" in ui_refine.taken(item["request"])


def _multi_screen_run(tmp_path, monkeypatch, names, rid, count):
    from main import ui_mockups

    repo = _repo(tmp_path)
    head = ui_candidates.refactor.git(repo, "rev-parse", "HEAD")
    screens = [{"name": name, "path": f"/{name.lower()}", "findings": [],
                "shots": {str(w): str(tmp_path / f"{name}-{w}.png") for w in ui_improve.SEEN}} for name in names]
    items = [{"id": n, "preset": "layout", "state": "done", "repairs": 0} for n in range(1, count + 1)]
    run = {"id": rid, "base": head, "created": 0, "phase": "build", "state": "done", "role": {"model": "opus", "effort": "high"},
           "spent": {"seconds": 0.0, "calls": 0, "tokens": 0, "unknown": False}, "screens": screens,
           "candidates": {"screens": [s["name"] for s in screens], "depth": "recompose", "identity": "app", "items": items}}
    monkeypatch.setattr(ui_improve, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(ui_mockups, "current_repo", lambda: repo)
    monkeypatch.setattr(ui_candidates, "current_repo", lambda: repo)
    monkeypatch.setattr(ui_improve, "launch", Mock())
    ui_improve.improvement.atomic(ui_improve.file_of(repo.name, run["id"]), run)
    ui_improve.improvement.atomic(ui_improve.folder_of(repo.name, run["id"]) / "kept.json", {
        s["name"]: {str(w): {} for w in ui_improve.WIDTHS} for s in screens})
    return repo, run, ui_improve.Worker(repo, run), screens, items


def test_take_mixed_with_pins_targets_and_scope_all(tmp_path, monkeypatch):
    from main import ui_mockups

    repo, run, worker, screens, items = _multi_screen_run(tmp_path, monkeypatch, ("Home", "Other", "Third"), "take-mix-001", 2)
    run, first = ui_mockups.save_round(worker, run, {**items[0], "summary": "c1", "label": "l", "answers": []},
                                       {s["name"]: MOCK_HTML for s in screens})
    run, second = ui_mockups.save_round(worker, run, {**items[1], "summary": "c2", "label": "l2", "answers": []},
                                        {s["name"]: MOCK_HTML.replace("Orders", f"{s['name']} B") for s in screens})
    ui_improve.update(repo.name, run["id"], state="done", candidates={**run["candidates"], "items": [first, second]})

    # Mixed: take on Home + pin/target on Other -> selected() returns [Home, Other], take carries only Home
    mixed = ui_candidates.revise(run["id"], 1, ui_candidates.Revision(
        pins=[ui_candidates.Pin(side="after", width=1920, x=0.1, y=0.2, screen="Other", note="Adjust Other")],
        targets=[ui_refine.Target(tag="button", selector="button", screen="Other", note="Fix btn")],
        take=ui_refine.Take(source=2, part="header", screen="Home"), screen="Home", scope="current"))
    mixed_item = mixed["candidates"]["items"][0]
    assert mixed_item["request"]["take"]["screen"] == "Home"
    assert mixed_item["request"]["take"]["shots"] == [second["views"]["Home"]["shots"][str(w)] for w in ui_improve.SEEN]
    assert "Home B" in mixed_item["request"]["take"]["diff"] and "Other B" not in mixed_item["request"]["take"]["diff"]
    assert [s["name"] for s in ui_mockups.selected(mixed["screens"], mixed_item)] == ["Home", "Other"]

    # Scope "all" with take -> take omits screen, includes all 3 screens' shots & diff, selected() returns all 3
    ui_improve.update(repo.name, run["id"], state="done", candidates={**mixed["candidates"], "items": [first, second]})
    all_req = ui_candidates.revise(run["id"], 1, ui_candidates.Revision(
        take=ui_refine.Take(source=2, part="theme"), screen="Home", scope="all"))
    all_item = all_req["candidates"]["items"][0]
    assert "screen" not in all_item["request"]["take"]
    assert all_item["request"]["take"]["shots"] == [
        second["views"][s["name"]]["shots"][str(w)] for s in screens for w in ui_improve.SEEN]
    assert all(f"{s['name']} B" in all_item["request"]["take"]["diff"] for s in screens)
    assert [s["name"] for s in ui_mockups.selected(all_req["screens"], all_item)] == ["Home", "Other", "Third"]


def test_multi_screen_batch_revision_updates_only_pinned_and_targeted_screens(tmp_path, monkeypatch):
    from main import ui_mockups

    repo, run, worker, screens, items = _multi_screen_run(tmp_path, monkeypatch, ("Settings", "Watch", "Library"), "batch-001", 1)
    item = {**items[0], "summary": "initial", "label": "l", "answers": [], "folded": []}
    run, item = ui_mockups.save_round(worker, run, item, {
        s["name"]: MOCK_HTML.replace("Orders", s["name"]) for s in screens})
    library_shots = item["views"]["Library"]["shots"]
    settings_shots = item["views"]["Settings"]["shots"]
    watch_shots = item["views"]["Watch"]["shots"]
    ui_improve.update(repo.name, run["id"], state="done")
    ui_candidates.revise(run["id"], 1, ui_candidates.Revision(
        text="Batch refine",
        pins=[ui_candidates.Pin(side="after", width=1920, x=0.2, y=0.3, screen="Settings", note="Bigger title")],
        targets=[ui_refine.Target(tag="button", selector="[data-testid=save]", screen="Watch", note="Save Watch")],
        screen="Watch", scope="current"))

    def turn(w, run, text, system, where, images=(), **options):
        assert "Current screen `Settings`" in text and "Current screen `Watch`" in text
        assert "Current screen `Library`" not in text
        return ('```ui-patch:Settings\n[{"target":"<h1>Settings</h1>","replacement":"<h1>Settings Updated</h1>"}]\n```\n'
                '```ui-patch:Watch\n[{"target":"Save</button>","replacement":"Save Watch</button>"}]\n```\n'
                '```ui-candidate\n{"label":"Batch","summary":"Updated Settings and Watch","answers":[],"folded":[]}\n```')

    with patch.object(ui_candidates.refactor, "turn", side_effect=turn):
        saved = ui_candidates.built(worker, ui_improve.load(repo.name, run["id"]))
    item = saved["candidates"]["items"][0]
    mockups = ui_mockups.read_mockups(item)
    assert "Settings Updated" in mockups["Settings"]
    assert "Save Watch</button>" in mockups["Watch"]
    assert "<h1>Library</h1>" in mockups["Library"]
    assert item["views"]["Library"]["shots"] == library_shots
    assert item["views"]["Settings"]["shots"] != settings_shots
    assert item["views"]["Watch"]["shots"] != watch_shots


@pytest.mark.parametrize("kind", ["new_pins", "drawn_pins", "take_only"])
def test_mockup_revisions_attach_numbered_pins_before_taken_screenshots(mockup_run, kind):
    from main import ui_mockups

    repo, run, worker = mockup_run
    item = {**run["candidates"]["items"][0], "summary": "initial", "label": "l", "answers": [], "folded": []}
    run, item = ui_mockups.save_round(worker, run, item, {"Home": MOCK_HTML, "Other": MOCK_HTML})
    source = [item["views"]["Other"]["shots"][str(width)] for width in ui_improve.SEEN]
    request = {"text": "Keep the source button", "pins": [] if kind == "take_only" else [
        {"side": "after", "width": 1920, "x": 0.25, "y": 0.2, "screen": "Home", "note": "This button"}],
        "take": {"source": 2, "part": "the button", "summary": "Source design", "diff": MOCK_HTML, "shots": source}}
    item = {**item, "state": "revise", "request": request}
    if kind == "drawn_pins":
        folder = ui_improve.folder_of(repo.name, run["id"]) / "candidates/1/1"
        folder.mkdir(parents=True)
        request["drawn"] = ui_candidates.drawn(worker, run["screens"], item, folder)
    run = ui_improve.update(repo.name, run["id"], candidates={**run["candidates"], "items": [item]})

    def turn(w, run, text, system, where, images=(), **options):
        saved = ui_improve.load(repo.name, run["id"])["candidates"]["items"][0]["request"]
        drawn = saved.get("drawn") or []
        assert bool(drawn) == bool(request["pins"])
        assert images == tuple(map(ui_improve.Path, [*drawn, *source]))
        assert all(path.is_file() for path in images)
        assert "its pictures attached last" in text and options["write"] is False and options["tools"] == ""
        return mockup_reply(["Home", "Other"], MOCK_HTML.replace("Save", "Send"))

    with patch.object(ui_candidates, "drawn", wraps=ui_candidates.drawn) as drawn, \
         patch.object(ui_candidates.refactor, "turn", side_effect=turn):
        saved = ui_candidates.built(worker, run)
    assert drawn.call_count == (1 if kind == "new_pins" else 0)
    assert saved["candidates"]["items"][0]["state"] == "done"


def test_mockup_endpoint_restricts_paths_and_injects_picker(mockup_run, tmp_path):
    from main import ui_mockups

    repo, run, worker = mockup_run
    item = {**run["candidates"]["items"][0], "summary": "s", "label": "l", "answers": []}
    _, item = ui_mockups.save_round(worker, run, item, {"Home": MOCK_HTML, "Other": MOCK_HTML})
    response = ui_mockups.mockup(run["id"], 1, screen="Home", pick=True)
    assert b'/api/ui/pick.js' in response.body and response.headers["cache-control"] == "no-store"
    policy = response.headers["content-security-policy"].split("; ")
    assert {"sandbox allow-scripts allow-forms", "form-action 'none'", "connect-src 'none'", "img-src data: blob:"} <= set(policy)
    css = ui_mockups.ui_fonts.offline_css("/api/ui/fonts")
    style = f'<style id="ui-offline-fonts">{css}</style>' if css else ""
    preview = ui_mockups.mockup(run["id"], 1, screen="Other", round=0).body.decode()
    assert preview == MOCK_HTML.replace("</head>", style + "</head>")
    assert ui_mockups.read_mockups(item)["Other"] == MOCK_HTML
    with pytest.raises(ui_candidates.HTTPException):
        ui_mockups.mockup(run["id"], 1, screen="Missing")
    outside = tmp_path / "outside.html"
    outside.write_text(MOCK_HTML, encoding="utf-8")
    ui_candidates.put(worker, run, item, mockups={"Home": str(outside)})
    with pytest.raises(ui_candidates.HTTPException):
        ui_mockups.mockup(run["id"], 1, screen="Home")
    with pytest.raises(ui_candidates.HTTPException):
        ui_mockups.mockup("../other", 1)


def test_mockup_variants_switch_without_live_server_and_accept_carries_other_screens(mockup_run):
    from main import ui_mockups, ui_variants

    repo, run, worker = mockup_run
    item = {**run["candidates"]["items"][0], "summary": "s", "label": "l", "answers": [], "folded": []}
    _, item = ui_mockups.save_round(worker, run, item, {"Home": MOCK_HTML, "Other": MOCK_HTML})
    run = ui_improve.update(repo.name, run["id"], state="done")
    ui_variants.ask(run["id"], 1, ui_variants.Ask(element=ui_variants.Element(tag="button", selector="button"),
                                                move="quieter", screen="Home"))
    run = ui_improve.load(repo.name, run["id"])
    item = run["candidates"]["items"][0]
    def turn(w, run, text, system, where, images=(), **options):
        assert options["write"] is False and options["tools"] == ""
        return "```ui-variants\n" + json.dumps([
            {"k": k, "label": "Save", "summary": "Changed", "answers": [], "folded": [],
             "patches": [{"target": "Save</button>", "replacement": f"Save {k}</button>"}]}
            for k in range(1, 4)]) + "\n```"
    with patch.object(ui_candidates.refactor, "turn", side_effect=turn) as called:
        _, item = ui_variants.varied(worker, run, item, repo)
    assert called.call_count == 1
    assert len(item["variants"]["items"]) == 3 and item["variants"]["shown"] == 1
    ui_improve.update(repo.name, run["id"], state="done")
    with patch.object(ui_variants.refactor, "git", side_effect=AssertionError("No checkout")):
        shown = ui_variants.show(run["id"], 1, 3)
        assert shown["candidates"]["items"][0]["variants"]["shown"] == 3
        with patch.object(ui_mockups, "shoot_mockups", side_effect=RuntimeError("Snapshot failed")), pytest.raises(RuntimeError):
            ui_variants.accept(run["id"], 1, 2)
        unchanged = ui_improve.load(repo.name, run["id"])["candidates"]["items"][0]
        assert unchanged["state"] == "done" and unchanged["variants"]["shown"] == 3 and len(unchanged["rounds"]) == 1
        folder = ui_improve.folder_of(repo.name, run["id"]) / "candidates/1"
        assert not list(folder.glob(".accept-*")) and not (folder / "1").exists()
        ui_variants.changed(repo, run["id"], ui_improve.load(repo.name, run["id"]),
                            {**unchanged, "variants": {**unchanged["variants"], "screen": ""}})
        shoot = ui_mockups.shoot_mockups
        def unlocked(*args, **kwargs):
            assert not ui_improve._files._is_owned()
            return shoot(*args, **kwargs)
        with patch.object(ui_mockups, "shoot_mockups", side_effect=unlocked), \
             patch.object(ui_variants, "changed", wraps=ui_variants.changed) as changed:
            accepted = ui_variants.accept(run["id"], 1, 2)["candidates"]["items"][0]
        assert changed.call_count == 1
    assert "Save 2</button>" in ui_mockups.read_mockups(accepted)["Home"]
    assert ui_mockups.read_mockups(accepted)["Other"] == MOCK_HTML
    assert accepted["variants"] is None and len(accepted["rounds"]) == 2
    assert not (ui_improve.folder_of(repo.name, run["id"]) / "candidates/1/variants").exists()
    assert all(ui_improve.Path(p).is_file() for p in accepted["mockups"].values())
    assert all(ui_improve.Path(p).with_suffix(".boxes.json").is_file()
               for view in accepted["views"].values() for p in view["shots"].values())


@pytest.mark.parametrize("change", ["round", "variant", "discard"])
def test_mockup_accept_rejects_concurrent_changes_and_cleans_staging(mockup_run, change):
    from main import ui_mockups, ui_variants

    repo, run, worker = mockup_run
    item = {**run["candidates"]["items"][0], "summary": "s", "label": "l", "answers": []}
    run, item = ui_mockups.save_round(worker, run, item, {"Home": MOCK_HTML, "Other": MOCK_HTML})
    folder = ui_improve.folder_of(repo.name, run["id"]) / "candidates/1"
    variants = []
    for k in (1, 2, 3):
        file = folder / f"variant-{k}.html"
        file.write_text(MOCK_HTML, encoding="utf-8")
        variants.append({"k": k, "mockup": str(file), "mockups": {**item["mockups"], "Home": str(file)},
                         "summary": "s", "label": "l", "answers": []})
    item = {**item, "variants": {"element": {"tag": "button", "selector": "button"}, "move": "quieter",
                                  "text": "", "screen": "Home", "shown": 1, "items": variants}}
    run, item = ui_candidates.put(worker, run, item)
    ui_improve.update(repo.name, run["id"], state="done")
    shoot = ui_mockups.shoot_mockups
    def concurrent(*args, **kwargs):
        assert not ui_improve._files._is_owned()
        result = shoot(*args, **kwargs)
        if change == "round":
            ui_candidates.put(worker, run, item, rounds=[*item["rounds"], {**item["rounds"][0], "n": 1}])
        elif change == "variant":
            ui_candidates.put(worker, run, item, variants={**item["variants"], "items": [
                {**v, "mockup": "changed.html"} if v["k"] == 1 else v for v in variants]})
        else:
            ui_variants.discard(run["id"], 1)
        return result
    with patch.object(ui_mockups, "shoot_mockups", side_effect=concurrent), \
         pytest.raises(ui_candidates.HTTPException) as refused:
        ui_variants.accept(run["id"], 1, 1)
    assert refused.value.status_code == 409
    assert not list(folder.glob(".accept-*")) and not (folder / "1").exists()
    saved = ui_improve.load(repo.name, run["id"])["candidates"]["items"][0]
    assert len(saved["rounds"]) == (2 if change == "round" else 1)


@pytest.mark.parametrize("baseline", ["present", "empty", "missing"])
def test_unmarked_mockup_adoption_validates_the_complete_kept_contract(mockup_run, baseline):
    from main import ui_adopt

    repo, run, _ = mockup_run
    file = ui_improve.folder_of(repo.name, run["id"]) / "kept.json"
    if baseline == "missing":
        file.unlink()
    else:
        ui_improve.improvement.atomic(file, {"Home": {str(ui_improve.KEPT_AT): {
            "buttons": [["save-order", True]], "links": [["/terms", True]]}}} if baseline == "present" else {})
    fields = ui_adopt.specs.fields
    def validated(repo, block, gate, **options):
        assert block["goal"].startswith("Port the approved") and len(block["out"]) == 3
        assert all(d["what"].strip() for d in block["decisions"])
        if baseline == "present":
            decisions = "\n".join(d["what"] for d in block["decisions"])
            assert "save-order" in decisions and "/terms" in decisions
            assert "save-order" not in block["goal"] and "action contract in decisions" in block["goal"]
            original = ui_candidates.held_each({"Home": {"buttons": [["save-order", True]],
                                                          "links": [["/terms", True]]}}, run, ui_candidates.screens_of(run))
            assert " ".join(original.split()) == " ".join(" ".join(d["what"] for d in block["decisions"][3:]).split())
        return fields(repo, block, gate, **options)
    with patch.object(ui_adopt.specs, "fields", side_effect=validated) as validator:
        result = ui_adopt.landing_mockup(repo, run, run["candidates"]["items"][0], ["approved.html"])("gate")
    assert validator.call_count == 1 and validator.call_args.kwargs == {"strict": False}
    assert all(d["what"].strip() for d in result["decisions"])
    assert "design-system.json" in result["decisions"][2]["what"]
    assert len(result["decisions"]) > 3 if baseline == "present" else len(result["decisions"]) == 3


def test_adoption_keeps_durable_action_keys_only(mockup_run):
    from main import ui_adopt

    repo, run, _ = mockup_run
    run["candidates"]["marks"] = {"1": "hide", "2": "keep"}
    ui_candidates.screens_of(run)[0]["composition"] = {"actions": [
        {"id": 2, "do": "Open", "keys": ["id:base-ui-_r_2"]},
        {"id": 1, "do": "Save", "keys": ["id:base-ui-_r_1", "id:radix-9", "id::r5:", "testid:save", "href:/save"]}]}
    fields = ui_adopt.landing_mockup(repo, run, run["candidates"]["items"][0], ["approved.html"])("gate")
    contract = str(fields["decisions"])
    assert "Open — keep" in contract and "Open — keep —" not in contract
    assert all(key in contract for key in ("Save", "hide", "testid:save", "href:/save"))
    assert not any(key in contract for key in ("id:base-ui-", "id:radix-", "id::r", "ui-candidate", "folded"))


@pytest.mark.parametrize("backend", [False, True])
def test_mockup_adoption_copies_approved_artifacts_and_ports_on_latest_main(mockup_run, monkeypatch, backend):
    from main import ui_adopt, ui_mockups, release_repair

    repo, run, worker = mockup_run
    item = {**run["candidates"]["items"][0], "summary": "approved design", "label": "l", "answers": []}
    _, item = ui_mockups.save_round(worker, run, item, {"Home": MOCK_HTML, "Other": MOCK_HTML})
    ui_improve.update(repo.name, run["id"], state="done")
    (repo / "new.txt").write_text("latest", encoding="utf-8")
    ui_candidates.refactor.git(repo, "add", ".")
    ui_candidates.refactor.git(repo, "commit", "-qm", "latest main")
    tip = ui_candidates.refactor.git(repo, "rev-parse", "HEAD")
    monkeypatch.setattr(ui_adopt, "active", lambda *args: None)
    captured = {}
    def pinned(repo, name, at, fields, source, branch, start_head, *, cell):
        assert cell == {"model": "codex:gpt-6.3-astra", "effort": "medium", "fast": False}
        captured.update(at=at, fields=fields("gate"), source=source, branch=branch, start_head=start_head)
        return "mockup-task"
    monkeypatch.setattr(release_repair, "pinned", pinned)
    adopted = ui_adopt.adopt(run["id"], 1, ui_adopt.Adoption(model="codex:gpt-6.3-astra", effort="medium", backend=backend))
    assert adopted["candidates"]["adopted"]["task"] == "mockup-task"
    assert captured["at"] == captured["start_head"] == tip and captured["branch"] == "main"
    goal = captured["fields"]["goal"]
    assert captured["source"]["backend"] is backend
    assert ("minimal backend" in goal) is backend
    assert ("without mocks" in str(captured["fields"]["done"])) is backend
    assert ("Backend changes" in str(captured["fields"]["out"])) is not backend
    assert "Port the approved" in goal and "1920×1080" in goal and "375×812" in goal
    assert goal.index("Step 1") < goal.index("Step 2") < goal.index("Step 3") < goal.index("rerun")
    assert "display: none" in goal and "delete replaced markup" in goal
    assert "API wiring" in goal and "test-queried" in goal and "terms and consent" in goal
    assert captured["fields"]["grounds"]["files"] == [] and len(captured["fields"]["out"]) == 3
    artifacts = list((ui_improve.folder_of(repo.name, run["id"]) / "adopted").iterdir())
    assert len(artifacts) == 8 and sum(p.suffix == ".html" for p in artifacts) == 2
    manifest = next(p for p in artifacts if p.name == "manifest.json")
    assert captured["source"]["manifest_sha256"] == ui_improve.improvement.file_hash(manifest)


def test_mockup_parse_repair_can_reveal_metadata_violations(mockup_run):
    from main import ui_mockups

    repo, run, parent = mockup_run
    valid = mockup_reply(["Home", "Other"])
    html = valid.split("\n```ui-candidate", 1)[0]
    replies = [html, html + "\n```ui-candidate\n{}\n```", valid]
    with patch.object(ui_candidates.refactor, "turn", side_effect=replies) as turn:
        result = ui_mockups.generated(parent.child(run), run, run["candidates"]["items"][0], run["screens"], "mockup", repo)
    assert turn.call_count == 3 and len(result["html"]) == 2


@pytest.mark.parametrize("broken", ["html", "metadata_missing", "metadata_json"])
def test_mockup_generation_repairs_invalid_output_once_and_child_usage_is_not_double_counted(mockup_run, broken):
    from main import ui_mockups

    repo, run, parent = mockup_run
    worker = parent.child(run)
    worker.budget.call()
    worker.budget.charge({"input_tokens": 11, "output_tokens": 4})
    worker.unknown = True
    valid = mockup_reply(["Home", "Other"])
    html = valid.split("\n```ui-candidate", 1)[0]
    invalid = {"html": '```ui-candidate\n{"label":"l","summary":"s","answers":[]}\n```',
               "metadata_missing": html, "metadata_json": html + '\n```ui-candidate\n{invalid JSON}\n```'}
    replies = [invalid[broken], valid if broken == "html" else valid[len(html):]]
    with patch.object(ui_candidates.refactor, "turn", side_effect=replies) as turn:
        result = ui_mockups.generated(worker, run, run["candidates"]["items"][0], run["screens"], "mockup", repo)
    assert len(result["html"]) == 2 and turn.call_count == 2 and worker.phase.endswith(":repair")
    prompt = turn.call_args.args[2]
    if broken == "html":
        assert "Return all HTML/patch fences and metadata" in prompt
    else:
        assert "Fix only this ui-candidate block" in prompt
        assert (html in prompt) == (broken == "metadata_missing")
        assert not turn.call_args.kwargs["tools"] and not turn.call_args.args[5]
        assert result["html"] == ui_mockups.mockup_blocks(valid, ["Home", "Other"])
    parent.absorb(worker)
    parent.collect(worker)
    assert parent.budget.used["calls"] == 1 and parent.budget.used["tokens"] == 15 and parent.unknown
    children = [parent.child(run), parent.child(run)]
    for child in children:
        child.active = Mock()
    parent.cancel()
    assert all(child.halt.is_set() for child in children)
    for child in children:
        child.active.chat.stop.assert_called_once()
        parent.collect(child)


def test_mockup_snapshot_records_overflow_at_fixed_host_size_without_network(mockup_run):
    from main import ui_mockups

    repo, run, worker = mockup_run
    run["screens"][0]["size"] = [800, 64]
    run["candidates"]["screens"] = ["Home"]
    run = ui_improve.update(repo.name, run["id"], screens=run["screens"], candidates=run["candidates"])
    html = MOCK_HTML.replace('<h1>', '<img src="https://offline.invalid/no.png"><h1 style="width:900px">')
    item = {**run["candidates"]["items"][0], "summary": "s", "label": "l", "answers": []}
    _, saved = ui_mockups.save_round(worker, run, item, {"Home": html})
    assert saved["shots"]["1920"] == saved["shots"]["375"]
    assert ui_refine.size_of(ui_improve.Path(saved["shots"]["1920"])) == (800, 64)
    assert saved["findings"][0]["widths"] == [1920]


def test_polish_holds_the_composition_in_the_concept_and_builder_requests_and_deeper_depths_rebuild_it():
    screens = [{"name": "Home", "path": "/", "findings": [], "shots": {}}]
    item = {"id": 2, "preset": "concept", "state": "queued", "concept": {
        "name": "c2", "line": "l", "pc": "p", "phone": "f", "references": [{"url": "https://example.com", "take": "t"}]}}
    earlier = [{"id": 1, "preset": "concept", "state": "done", "summary": "s"}]
    for depth in ui_candidates.DEPTHS:
        asked = ui_candidates.concept_text(screens, depth)
        built = ui_candidates.build_text({"candidates": {"identity": "i", "depth": depth}}, screens, item, {}, earlier)
        rebuilds = "never two colourings" in asked and "different composition" in built
        assert rebuilds == (depth != "polish"), depth
        assert ("does not rebuild it" in asked and "answer the findings differently" in built) == (depth == "polish")
    assert "attached as pictures" in built
    assert "attached" not in ui_candidates.aim(item)   # a revision or a rebuild carries no reference pictures
    assert ui_candidates.candidate_shape({"summary": "s", "label": "l", "answers": [2, 1, 2]}, 2) == {
        "summary": "s", "label": "l", "answers": [1, 2]}
    for bad in ({"summary": "s", "label": "l", "answers": [3]}, {"summary": "s", "answers": []}):
        with pytest.raises(ValueError):
            ui_candidates.candidate_shape(bad, 2)
    with pytest.raises(ValueError, match=r"\[\]"):
        ui_candidates.candidate_shape({"summary": "s", "label": "l", "answers": [1]}, 0)


def test_an_element_is_lost_when_it_is_gone_or_empty_never_when_its_wording_changes():
    before = {"buttons": [["go", True], ["#2", True]], "fields": [["q", False]], "headings": [["#1", True]],
              "text": ["Orders", "Search"]}
    reworded = {"buttons": [["go", True], ["#2", True]], "fields": [["q", False]], "headings": [["#1", True]],
                "text": ["Your orders", "Find"]}
    assert ui_improve.lost(before, reworded) == []
    assert ui_improve.lost(before, {**reworded, "buttons": [["#2", True]]}) == ["버튼 `go` 이(가) 사라졌다"]
    assert ui_improve.lost(before, {**reworded, "headings": [["#1", False]]}) == ["제목 `#1` 이(가) 비었다"]


def test_preparing_a_route_runs_ready_without_images_and_honors_cancellation(tmp_path):
    from playwright.sync_api import sync_playwright

    worker = SimpleNamespace(halt=threading.Event(), phase="")
    prepared, pages = [], []
    route = {"name": "Home", "path": "/", "ready": "document.body.textContent = 'Ready'; console.info('prepared')"}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        new_page = browser.new_page

        def watched(**options):
            page = new_page(**options)
            page.route("**/*", lambda r: r.fulfill(body="<h1>Waiting</h1>", content_type="text/html"))
            page.on("console", lambda message: prepared.append(message.text))
            page.screenshot = Mock(side_effect=AssertionError("Preparation must not write a screenshot"))
            pages.append(page)
            return page

        try:
            session = ui_verification.Shots(worker, browser, "https://prepared.test", tmp_path)
            with patch.object(browser, "new_page", side_effect=watched) as opened, \
                 patch.object(ui_improve, "WIDTHS", (375,)), patch.object(ui_refine, "boxed") as boxed:
                session.prepare(route)
                assert prepared == ["prepared"] and pages[0].is_closed()
                pages[0].screenshot.assert_not_called()
                boxed.assert_not_called()
                worker.halt.set()
                with pytest.raises(ui_candidates.refactor.Stop) as stop:
                    session.prepare(route)
                assert stop.value.reason == "cancelled" and opened.call_count == 1
        finally:
            browser.close()
    assert not list(tmp_path.rglob("*.png")) and not list(tmp_path.rglob("*.boxes.json"))


@pytest.mark.parametrize("size", [None, [800, 64]])
def test_session_detection_scans_a_fixed_size_once_and_each_normal_width(tmp_path, size):
    worker = SimpleNamespace(halt=threading.Event(), phase="")
    route = {"name": "Home", "path": "/", **({"size": size} if size else {})}
    widths = (375, 1280, 1920)
    expected = [tuple(size)] if size else [ui_improve.viewport({}, width) for width in widths]
    session = ui_verification.Shots(worker, Mock(), "https://prepared.test", tmp_path)
    with patch.object(ui_improve, "WIDTHS", widths), patch.object(ui_improve, "detected", return_value=[FOUND]) as detected, \
            patch.object(ui_improve, "captured") as capture, patch.object(ui_improve.ui_scan, "port", return_value=12345):
        assert session.detect(route) == [FOUND] * len(expected)
    assert capture.call_args_list == [call(session.browser, session.url, route, width, None)
                                      for width in (widths[:1] if size else widths)]
    assert detected.call_args_list == [call(tmp_path, 12345, x, halt=worker.halt) for x, _ in expected]


BUTTON = '<button data-testid="go">Search</button>'
# The one finding each builder answers by number; the detector is a stand-in.
FOUND = {"source": "detect", "tier": "reflex", "rule": "flat", "name": "flat", "what": "flat hierarchy", "where": "",
         "widths": [375]}


def diagnosed(w, repo, rid: str = "run-0001", both: bool = False) -> dict:
    """Run `rid`'s base commit diagnosed on its `Orders` route, ready for the identity turn; `both` picks a second
    screen, `Again` (the same page at another address), to change together with it."""

    routes = [{"name": "Orders", "path": "/"}] + ([{"name": "Again", "path": "/?again"}] if both else [])
    ui_improve.based(w, ui_improve.load(repo.name, rid))
    ui_improve.update(repo.name, rid, phase="shoot", profile={
        "command": f'& "{sys.executable}" serve.py', "routes": routes, "note": ""})
    ui_improve.shot(w, ui_improve.load(repo.name, rid))
    return ui_improve.update(repo.name, rid, phase="identity", candidates={
        **({"screens": ["Orders", "Again"]} if both else {"screen": "Orders"}),   # one as a run from before has it
        "depth": "polish", "identity": "", "items": []})


@pytest.fixture
def launch_run(tmp_path):
    """Real candidate branches, app launches and browser shots; one width and no detector or paid model."""

    repo = _repo(tmp_path)
    for name, text in (("index.html", PAGE), ("serve.py", SERVE)):
        (repo / name).write_text(text, encoding="utf-8")
    ui_candidates.refactor.git(repo, "add", ".")
    ui_candidates.refactor.git(repo, "commit", "-qm", "launch fixture")
    run = {"id": "launch-0001", "created": 0, "state": "running", "phase": "base", "role": {"model": "opus", "effort": "high"},
           "spent": {"seconds": 0.0, "calls": 0, "tokens": 0, "unknown": False}}
    with patch.object(ui_improve, "RUNS", tmp_path / "records"), \
         patch.object(ui_improve, "WIDTHS", (1280,)), patch.object(ui_improve, "SEEN", (1280,)), \
         patch.object(ui_improve, "detected", return_value=[]), \
         patch.object(ui_improve, "place", lambda r, rid: tmp_path / "base" / rid), \
         patch.object(ui_candidates, "place", lambda r, rid, i: tmp_path / "candidates" / str(i["id"])):
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, run["id"]), run)
        worker = ui_improve.Worker(repo, run)
        run = diagnosed(worker, repo, run["id"])
        items = [{"id": n, "preset": "hierarchy", "state": "queued", "repairs": 0} for n in (1, 2)]
        run = ui_improve.update(repo.name, run["id"], phase="build", candidates={**run["candidates"], "items": items})
        try:
            yield worker, run
        finally:
            for path in (tmp_path / "candidates").glob("*"):
                ui_improve.dropped(repo, path)
            ui_improve.dropped(repo, tmp_path / "base" / run["id"])


@pytest.mark.parametrize("failure", ["exited", "resume", "ready", "seed", "setup"])
def test_candidate_launch_failures_repair_and_the_next_candidate_finishes(launch_run, failure):
    worker, run = launch_run
    broken = f"import sys\nsys.stderr.write({BUILD_ERROR!r})\nsys.exit(1)\n"
    if failure == "ready":
        run["screens"][0]["ready"] = "window.checkReady()"
    if failure == "setup":
        run["profile"]["setup"] = "window.checkReady()"
    if failure == "seed":
        run["profile"]["seed"] = "seed.json"
    run = ui_improve.update(worker.repo.name, worker.rid, profile=run["profile"], screens=run["screens"])
    if failure == "resume":
        item = run["candidates"]["items"][0]
        path = ui_candidates.checkout(worker, run, item)
        (path / "serve.py").write_text(broken, encoding="utf-8")
        commit, _ = ui_candidates.committed(path, item)
        run, _ = ui_candidates.put(worker, run, item, state="built", commit=commit, summary="broken", answers=[])
    calls = []

    def turn(w, record, text, system, where, images=(), **options):
        repairing = "not finished" in text
        calls.append((where.name, repairing, text))
        if repairing:
            assert ("Library.svelte:516:10" if failure in ("exited", "resume") else
                    "checkReady" if failure in ("ready", "setup") else "seed.json") in text
            assert "\x1b[" not in text
        (where / "serve.py").write_text(broken if where.name == "1" and not repairing else SERVE, encoding="utf-8")
        html = PAGE.replace("<h1>", '<h1 style="color:navy">')
        if failure in ("ready", "setup") and (repairing or where.name == "2"):
            html += "<script>window.checkReady = () => true</script>"
        (where / "index.html").write_text(html, encoding="utf-8")
        if failure == "seed" and (repairing or where.name == "2"):
            (where / "seed.json").write_text('[{"method":"GET","path":"/"}]', encoding="utf-8")
        return '```ui-candidate\n{"label":"l","summary":"repaired","answers":[]}\n```'

    # Only the exited cases fail to start. Other cases must reach their own validation.
    if failure in ("ready", "seed", "setup"):
        broken = SERVE
    with patch.object(ui_improve.refactor, "turn", side_effect=turn):
        while run["phase"] == "build":
            run = ui_candidates.legacy_built(worker, run)
    first, second = run["candidates"]["items"]
    assert first["repairs"] == 1 and first["problems"] == [] and second["repairs"] == 0
    assert first["state"] == second["state"] == "done" and run["state"] == "done"
    assert [(name, repair) for name, repair, _ in calls] == (
        [("1", True), ("2", False)] if failure == "resume" else [("1", False), ("1", True), ("2", False)])
    if failure in ("exited", "resume"):
        assert ui_improve.oneshot_look.ANSI.sub("", BUILD_ERROR).strip() in calls[-2][2]


def test_unchanged_repairs_stop_at_the_launch_limit_with_the_compiler_error(launch_run):
    worker, run = launch_run

    def unchanged(w, record, text, system, where, images=(), **options):
        (where / "serve.py").write_text(f"import sys\nprint({BUILD_ERROR!r})\nsys.exit(1)\n", encoding="utf-8")
        return '```ui-candidate\n{"label":"l","summary":"still broken","answers":[]}\n```'

    with patch.object(ui_improve.refactor, "turn", side_effect=unchanged) as builder, \
         pytest.raises(ui_candidates.refactor.Stop) as stop:
        ui_candidates.legacy_built(worker, run)
    assert builder.call_count == 1 + ui_candidates.MAX_LAUNCH_REPAIRS
    assert stop.value.reason == "app" and stop.value.kind == "exited"
    assert "Library.svelte:516:10" in stop.value.detail and "\x1b[" not in stop.value.detail
    saved = ui_improve.load(worker.repo.name, worker.rid)["candidates"]["items"]
    assert saved[0]["repairs"] == ui_candidates.MAX_LAUNCH_REPAIRS and saved[1]["state"] == "queued"


@pytest.mark.parametrize("reason,kind", [("cancelled", ""), ("detect", ""),
                                        *(("app", k) for k in ("timeout", "port", "tree", ""))])
def test_infrastructure_and_cancel_stops_never_request_a_repair(launch_run, reason, kind):
    worker, run = launch_run
    run["candidates"]["items"][0]["state"] = "built"
    failure = ui_candidates.refactor.Stop(reason, "infrastructure failure", kind)
    with patch.object(ui_improve, "opened", side_effect=failure), patch.object(ui_improve, "asked") as builder, \
         pytest.raises(ui_candidates.refactor.Stop) as stop:
        ui_candidates.legacy_built(worker, run)
    assert stop.value is failure and not builder.called
    assert run["candidates"]["items"][0]["repairs"] == 0


@pytest.mark.parametrize("during", ["opened", "take"])
def test_cancelling_a_ready_failure_preserves_candidate_state_and_repairs(launch_run, during):
    worker, run = launch_run
    run, item = ui_candidates.put(worker, run, run["candidates"]["items"][0], state="built")

    def fail(*args, **options):
        worker.halt.set()
        raise ui_candidates.refactor.Stop("ready", "late ready failure")

    @contextmanager
    def opened(*args):
        if during == "opened":
            fail()
        yield fail

    with patch.object(ui_improve, "opened", opened), \
         patch.object(ui_improve, "asked", side_effect=ui_candidates.refactor.Stop("cancelled")) as builder, \
         pytest.raises(ui_candidates.refactor.Stop) as stop:
        ui_candidates.legacy_built(worker, run)
    assert stop.value.reason == "cancelled" and stop.value.__cause__.reason == "ready"
    assert not builder.called
    saved = ui_improve.load(worker.repo.name, worker.rid)["candidates"]["items"][0]
    assert saved == item and (saved["state"], saved["repairs"]) == ("built", 0)


@pytest.fixture
def verification_run(tmp_path, monkeypatch):
    """Real saved candidate state and commits; instrument the shots to count costly verification work."""

    repo = _repo(tmp_path)
    widths = (375, 1280, 1920)
    screens = [{"name": name, "path": "/" + name.lower(), "ready": "prepare()", "findings": [FOUND],
                "shots": {str(w): str(tmp_path / f"{name}-{w}.png") for w in widths},
                "composition": {"wrong": False, "why": "sound", "actions": [
                    {"id": n, "do": name + " save", "keys": [f"id:save-{n}"]}]}}
               for n, name in enumerate(("Orders", "Again"), 1)]
    records = {s["name"]: {"elements": [[s["composition"]["actions"][0]["keys"], True]]} for s in screens}
    run = {"id": "verify-0001", "created": 0, "state": "running", "phase": "build", "profile": {},
           "role": {"model": "opus", "effort": "high"}, "spent": {"seconds": 0.0, "calls": 0, "tokens": 0, "unknown": False},
           "base": ui_candidates.refactor.git(repo, "rev-parse", "HEAD"), "screens": screens,
           "candidates": {"screens": ["Again", "Orders"], "depth": "polish", "identity": "plain", "marks": {
               "1": "hide", "2": "hide"}, "items": [
                   {"id": 1, "preset": "hierarchy", "state": "queued", "repairs": 0}]}}
    monkeypatch.setattr(ui_improve, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(ui_improve, "WIDTHS", widths)
    monkeypatch.setattr(ui_candidates, "checkout", lambda *args: repo)
    monkeypatch.setattr(ui_improve, "dropped", lambda *args: None)
    ui_improve.improvement.atomic(ui_improve.file_of(repo.name, run["id"]), run)
    ui_improve.improvement.atomic(ui_improve.folder_of(repo.name, run["id"]) / "kept.json", {
        name: {str(w): record for w in widths} for name, record in records.items()})
    state = SimpleNamespace(builds=[], events=[], launches=0, record=lambda s: records[s["name"]],
                            reply={"summary": "current summary", "label": "l", "answers": [1], "folded": []})

    def asked(w, run, phase, text, block, shape, images, **options):
        state.builds.append((text, images))
        (repo / "candidate.txt").write_text(str(len(state.builds)), encoding="utf-8")
        return shape(state.reply)

    class Shots:
        def __call__(self, screen, picture, reach=None, *, scan=True):
            state.events.append(("shot", state.launches, screen["name"], picture(375).parent.name, scan))
            return ({str(w): str(picture(w)) for w in widths}, [], {str(w): state.record(screen) for w in widths})

        def prepare(self, screen):
            state.events.append(("prepare", state.launches, screen["name"]))

        def detect(self, screen):
            state.events.append(("detect", state.launches, screen["name"]))
            return [FOUND]

    @contextmanager
    def opened(*args):
        state.launches += 1
        yield Shots()

    monkeypatch.setattr(ui_improve, "asked", asked)
    monkeypatch.setattr(ui_improve, "opened", opened)
    return ui_improve.Worker(repo, run), run, state, records


def test_verification_shoots_in_diagnosis_order_and_keeps_picked_views_and_paths(verification_run):
    worker, run, state, _ = verification_run
    item = ui_candidates.legacy_built(worker, run)["candidates"]["items"][0]
    assert [(e[2], e[3], e[4]) for e in state.events if e[0] == "shot"] == [
        ("Orders", "screen-2", False), ("Again", "0", False)]
    assert list(item["views"]) == ["Again", "Orders"]
    assert item["shots"] == item["views"]["Again"]["shots"]
    assert [e[:3] for e in state.events] == [
        ("shot", 1, "Orders"), ("shot", 1, "Again"), ("detect", 1, "Orders"), ("detect", 1, "Again")]


def test_legacy_revision_attaches_fixed_window_once(verification_run):
    worker, run, state, _ = verification_run
    orders, again = run["screens"]
    orders["size"] = [400, 300]
    item = run["candidates"]["items"][0]
    item.update(state="revise", request={"text": "Adjust layout", "pins": []},
                views={s["name"]: {"shots": s["shots"]} for s in run["screens"]})
    ui_candidates.legacy_built(worker, run)
    assert state.builds[0][1] == ui_candidates.seen([again, orders])
    assert len(state.builds[0][1]) == 3


def test_an_unpicked_predecessor_prepares_shared_state_without_shots(verification_run):
    worker, run, state, _ = verification_run
    run["candidates"]["screens"] = ["Again"]
    item = ui_candidates.legacy_built(worker, run)["candidates"]["items"][0]
    assert list(item["views"]) == ["Again"]
    assert [e[:3] for e in state.events] == [
        ("prepare", 1, "Orders"), ("shot", 1, "Again"), ("detect", 1, "Again")]


def test_a_repair_without_a_commit_keeps_the_full_prompt_and_replaces_metadata(verification_run):
    worker, run, state, _ = verification_run
    run["candidates"]["items"][0].update(state="repair", repair_screens=["Again"], answers=[1],
                                        folded=[{"action": 1, "opener": "label:Old"}],
                                        problems=["repair-without-a-commit"])
    state.reply.update(answers=[], folded=[])
    item = ui_candidates.legacy_built(worker, run)["candidates"]["items"][0]
    text = state.builds[0][0]
    assert "Build candidate" in text and all(t in text for t in ("`Orders`", "`Again`", "repair-without-a-commit"))
    assert item["answers"] == item["folded"] == []


def test_local_repairs_skip_passing_shots_and_detection_until_a_fresh_full_pass(verification_run):
    worker, run, state, records = verification_run
    state.reply["folded"] = [{"action": 1, "opener": "label:Untouched"}]

    def record(s):
        if s["name"] == "Again" and len(state.builds) < 3:
            return {"elements": []}
        return records[s["name"]]

    state.record = record
    original_asked = ui_improve.asked

    def asked(*args, **options):
        # Localized replies often omit another screen's folds and answers; the server must preserve them.
        if state.builds:
            state.reply.update(folded=[], answers=[])
        return original_asked(*args, **options)

    with patch.object(ui_improve, "asked", asked):
        item = ui_candidates.legacy_built(worker, run)["candidates"]["items"][0]
    assert item["repairs"] == 2 and item["answers"] == [1]
    assert item["folded"] == [{"action": 1, "opener": "label:Untouched"}]
    for text, images in state.builds[1:]:
        assert "`Again`" in text and "`Orders`" not in text and "id:save-2" in text and "id:save-1" not in text
        assert "current summary" in text and "minimal, surgical" in text
        assert images == tuple(ui_candidates.seen([run["screens"][1]]))
    assert [e[:3] for e in state.events] == [
        ("shot", 1, "Orders"), ("shot", 1, "Again"),
        ("prepare", 2, "Orders"), ("shot", 2, "Again"),
        ("prepare", 3, "Orders"), ("shot", 3, "Again"),
        ("shot", 4, "Orders"), ("shot", 4, "Again"),
        ("detect", 4, "Orders"), ("detect", 4, "Again")]


@pytest.mark.parametrize("empty", [False, True])
def test_stalled_kept_or_empty_repairs_stop_saved_and_can_resume(verification_run, empty):
    worker, run, state, _ = verification_run
    state.record = lambda s: {"elements": []}
    commits = patch.object(ui_candidates, "committed", return_value=("", [])) if empty else nullcontext()
    with commits:
        for attempt in (1, 2):
            with pytest.raises(ui_candidates.refactor.Stop) as stop:
                ui_candidates.legacy_built(worker, run)
            run = ui_improve.load(worker.repo.name, worker.rid)
            item = run["candidates"]["items"][0]
            assert stop.value.reason == "repair" and item["state"] == "repair"
            assert item["repairs"] == attempt * (ui_candidates.MAX_STALLED_REPAIRS + 1)
            assert item["problems"] and all(p in stop.value.detail for p in item["problems"])
            assert bool(item["repair_screens"]) != empty
    assert not any(e[0] == "detect" for e in state.events)


def test_shrinking_repairs_continue_past_three_failures_but_obey_the_safety_ceiling(verification_run):
    worker, run, state, _ = verification_run
    problems = [f"missing-{n}" for n in range(ui_candidates.MAX_KEPT_REPAIRS + 2)]

    def missing(path, c, screens, kept, item, shot):
        return problems[len(state.builds):] if screens[0]["name"] == "Again" else []

    with patch.object(ui_candidates, "missing", side_effect=missing), pytest.raises(ui_candidates.refactor.Stop):
        ui_candidates.legacy_built(worker, run)
    saved = ui_improve.load(worker.repo.name, worker.rid)["candidates"]["items"][0]
    assert saved["repairs"] == len(state.builds) == ui_candidates.MAX_KEPT_REPAIRS
    assert saved["state"] == "repair" and saved["problems"]


def test_repairs_that_keep_shrinking_finish_after_more_than_three_failures(verification_run):
    worker, run, state, _ = verification_run

    def missing(path, c, screens, kept, item, shot):
        return [f"missing-{n}" for n in range(max(0, 5 - len(state.builds)))] if screens[0]["name"] == "Again" else []

    with patch.object(ui_candidates, "missing", side_effect=missing):
        item = ui_candidates.legacy_built(worker, run)["candidates"]["items"][0]
    assert item["state"] == "done" and item["repairs"] == 4 and len(state.builds) == 5


def test_final_full_verification_catches_a_regression_on_a_previously_passing_screen(verification_run):
    worker, run, state, records = verification_run

    def record(s):
        broken = "Again" if len(state.builds) == 1 else "Orders" if len(state.builds) == 2 else None
        return {"elements": []} if s["name"] == broken else records[s["name"]]

    state.record = record
    item = ui_candidates.legacy_built(worker, run)["candidates"]["items"][0]
    assert item["state"] == "done" and item["repairs"] == 2
    assert "`Again`" in state.builds[1][0] and "`Orders`" in state.builds[2][0]
    assert state.launches == 5
    assert {e[1] for e in state.events if e[0] == "detect"} == {5}


def test_oscillating_repairs_stop_instead_of_mistaking_changed_problems_for_progress(verification_run):
    worker, run, state, _ = verification_run

    def missing(path, c, screens, kept, item, shot):
        return ["missing-a" if len(state.builds) % 2 else "missing-b"] if screens[0]["name"] == "Again" else []

    with patch.object(ui_candidates, "missing", side_effect=missing), pytest.raises(ui_candidates.refactor.Stop):
        ui_candidates.legacy_built(worker, run)
    saved = ui_improve.load(worker.repo.name, worker.rid)["candidates"]["items"][0]
    assert saved["repairs"] == ui_candidates.MAX_STALLED_REPAIRS + 1 and saved["state"] == "repair"


def test_a_predecessors_ready_failure_leaves_localized_repair_mode(verification_run):
    worker, run, state, records = verification_run
    state.record = lambda s: {"elements": []} if s["name"] == "Again" and len(state.builds) == 1 else records[s["name"]]
    original_opened = ui_improve.opened

    @contextmanager
    def opened(*args):
        with original_opened(*args) as take:
            if state.launches == 2:
                raise ui_candidates.refactor.Stop("ready", "Orders preparation failed")
            yield take

    with patch.object(ui_improve, "opened", opened):
        item = ui_candidates.legacy_built(worker, run)["candidates"]["items"][0]
    assert item["state"] == "done" and item["repairs"] == 2
    assert "`Orders`" not in state.builds[1][0]
    assert all(text in state.builds[2][0] for text in ("`Orders`", "`Again`", "Orders preparation failed"))


def test_a_repair_covering_every_picked_screen_needs_no_extra_preflight_launch(verification_run):
    worker, run, state, records = verification_run
    run["candidates"]["screens"] = ["Again"]
    state.record = lambda s: {"elements": []} if len(state.builds) == 1 else records[s["name"]]
    item = ui_candidates.legacy_built(worker, run)["candidates"]["items"][0]
    assert item["state"] == "done" and item["repairs"] == 1 and state.launches == 2
    assert [e[:3] for e in state.events] == [
        ("prepare", 1, "Orders"), ("shot", 1, "Again"),
        ("prepare", 2, "Orders"), ("shot", 2, "Again"), ("detect", 2, "Again")]


def test_two_concepts_are_built_on_their_branches_shot_and_repaired_until_they_keep_everything(tmp_path):
    """The base commit's diagnosis, then the concept turn with web tools and two builder turns, the second seeing
    the first's pictures. The first builder drops the search button and edits a test; the test file is put back and
    the candidate goes back until the button is on the page again, reworded. The model, the detector and the
    reference sites are stand-ins; git, the app and the browser are real."""

    repo = _repo(tmp_path)
    (repo / "index.html").write_text(PAGE, encoding="utf-8")
    (repo / "serve.py").write_text(SERVE, encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "page.test.js").write_text("// the page's test\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "page"], check=True)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    calls = []

    def turn(w, run, text, system, where, images=(), write=False, tools="", **options):
        calls.append({"write": write, "tools": tools, "images": len(images), "where": where.name, "text": text,
                      "text_repair": text if "지켜야 할 것을 잃었다" in text else ""})
        if "ui-concepts" in text:
            return concepts(text)
        page = (where / "index.html").read_text(encoding="utf-8")
        if text.startswith("Revise candidate"):
            page = page.replace('style="margin:0"', 'style="margin:0;background:#f5f5f5"')
        elif where.name.endswith("-1") and "not finished" not in text:
            page = page.replace(BUTTON, "")
            (where / "tests" / "page.test.js").write_text("// loosened\n", encoding="utf-8")
        elif where.name.endswith("-1"):
            page = page.replace("</body>", '<button data-testid="go">Find</button></body>')
        else:
            page = page.replace("<h1>", f'<h1 style="letter-spacing:{where.name[-1]}px">')
        (where / "index.html").write_text(page, encoding="utf-8")
        return '```ui-candidate\n{"label": "l", "answers": [1], "summary": "changed"}\n```'

    run = {"id": "run-0001", "spent": {"seconds": 0.0, "calls": 0, "tokens": 0, "unknown": False},
           "created": 0, "state": "running", "phase": "base", "role": {"model": "opus", "effort": "high"}}
    with patch.object(ui_improve, "RUNS", tmp_path / "runs"), \
         patch.object(ui_improve, "detected", return_value=[FOUND]), \
         patch.object(ui_improve, "WIDTHS", (375, 1280, 1920)), \
         patch.object(ui_improve.refactor, "turn", side_effect=turn), \
         patch.object(ui_improve, "place", lambda r, rid: tmp_path / "wt" / rid), \
         patch.object(ui_candidates, "place", lambda r, rid, item: tmp_path / "wt" / f"cand-{item['id']}"), \
         patch.object(ui_candidates, "referenced", side_effect=unshot):
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, run["id"]), run)
        w = ui_improve.Worker(repo, run)
        run = ui_candidates.identified(w, diagnosed(w, repo, both=True))
        assert calls[-1]["tools"] == ui_candidates.SEARCH   # the concept turn searches the web for its references
        assert (run["phase"], run["state"], run["candidates"]["items"]) == ("presets", "waiting", [])
        assert [c["name"] for c in run["candidates"]["concepts"]] == ["c1", "c2"]
        assert [p["screen"] for p in run["candidates"]["purposes"]] == ["Orders", "Again"]
        with patch.object(ui_candidates, "current_repo", return_value=repo), patch.object(ui_improve, "launch"), \
             patch.object(ui_improve, "current_repo", return_value=repo):
            stopped = ui_improve.cancel("run-0001")   # stopped at the question, then resumed: the question again
            assert (stopped["state"], stopped["stopped"]["detail"]) == ("stopped", "후보 방향을 확인하기 전에 멈췄다")
            with pytest.raises(ui_candidates.HTTPException):
                ui_candidates.confirmed("run-0001")
            run = ui_improve.resume("run-0001")
            assert (run["phase"], run["state"], run["stopped"]) == ("presets", "waiting", None)
            run = ui_candidates.confirmed("run-0001")
        while run["phase"] == "build":
            run = ui_candidates.legacy_built(w, run)
        built = run
        with patch.object(ui_candidates, "current_repo", return_value=repo), patch.object(ui_improve, "launch"):
            run = ui_candidates.revise("run-0001", 2, ui_candidates.Revision(text="calmer", pins=[
                ui_candidates.Pin(side="after", width=1920, x=0.1, y=0.05, note="this title, larger")],
                targets=[ui_refine.Target(tag="li", selector="ul > li:nth-of-type(2)", whole=3,
                                          run_selector="ul > li", note="every row tighter", screen="Again")]))
        assert run["phase"] == "build" and run["candidates"]["items"][1]["state"] == "revise"
        while run["phase"] == "build":
            run = ui_candidates.legacy_built(w, run)
    run, before = built, run   # the set as the build left it, then the same after one round on candidate 2
    revised = before["candidates"]["items"][1]
    assert [r["n"] for r in revised["rounds"]] == [0, 1] and revised["rounds"][0]["request"] is None
    assert revised["rounds"][1]["request"]["pins"][0]["note"] == "this title, larger"
    assert revised["rounds"][1]["request"]["targets"][0]["whole"] == 3
    assert "change every member of the run alike" in next(c["text"] for c in calls if c["text"].startswith("Revise"))
    assert revised["rounds"][1]["commit"] == revised["commit"] != revised["rounds"][0]["commit"]
    assert ui_improve.Path(revised["request"]["drawn"][0]).is_file()
    assert revised["shots"]["1920"].endswith(str(ui_improve.Path("candidates", "2", "1", "1920.png")))
    log = subprocess.run(["git", "-C", str(repo), "log", "--format=%s", f"{run['base']}..{revised['branch']}"],
                         capture_output=True, text=True).stdout.splitlines()
    assert log == ["ui-improve candidate 2: c2, round 1", "ui-improve candidate 2: c2"]
    assert calls[-1]["images"] == 1   # the one pinned picture, pins drawn
    assert run["state"] == "done" and run["candidates"]["identity"].startswith("`Orders`: Orders: find an order")
    assert run["candidates"]["identity"].endswith("Held: #222 on white")
    first, *rest = run["candidates"]["items"]
    assert [ui_candidates.took(i) for i in run["candidates"]["items"]] == ["c1", "c2"]
    assert first["repairs"] == 1 and first["reverted"] == ["tests/page.test.js"] and first["problems"] == []
    # Both screens were held to what they keep: the lost button was named on each.
    repair = next(c for c in calls if c["write"] and c["text_repair"])
    assert "`Orders` " in repair["text_repair"] and "`Again` " in repair["text_repair"]
    shown = subprocess.run(["git", "-C", str(repo), "show", f"{first['branch']}:index.html"], capture_output=True,
                           text=True).stdout
    assert "Find" in shown and "Search" not in shown   # reworded, kept
    assert subprocess.run(["git", "-C", str(repo), "show", f"{first['branch']}:tests/page.test.js"],
                          capture_output=True, text=True).stdout == "// the page's test\n"
    for item in run["candidates"]["items"]:
        assert item["state"] == "done" and item["files"] == ["index.html"] and item["structural"] == []
        assert sorted(map(int, item["shots"])) == [375, 1280, 1920]
        assert all(ui_improve.Path(p).is_file() for p in item["shots"].values())
        # Each picked screen shot apart; the first's at the top, where a card from before reads it.
        assert list(item["views"]) == ["Orders", "Again"] and item["views"]["Orders"]["shots"] == item["shots"]
        assert "fates" not in item["views"]["Orders"]   # a run with no marks has no actions to say the fate of
        assert all(ui_improve.Path(item["shots"][w]).with_suffix(".boxes.json").is_file() for w in ("375", "1920"))
        again = item["views"]["Again"]["shots"]
        assert all(ui_improve.Path(p).is_file() and "screen-2" in p for p in again.values())
        assert re.fullmatch(r"ui-improve/run-0001/\d-\w+", item["branch"])
    writes = [c for c in calls if c["write"]]   # two builds, one repair, one revision
    assert len(writes) == 4 and all(c["tools"] == ui_candidates.TOOLS for c in writes)
    # Both screens as they are now; the second build sees the first candidate's two screens too, told to differ.
    assert [c["images"] for c in writes[:3]] == [4, 4, 8]
    assert "Concept \"c2\"" in writes[2]["text"] and "candidate 1 (c1)" in writes[2]["text"]
    assert "Earlier candidates" not in writes[0]["text"]
    assert not any((tmp_path / "wt").iterdir())   # every worktree went; the branches stay
    assert subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                          text=True).stdout.strip() == head


def test_candidates_start_on_a_finished_diagnosis_once_and_more_asks_for_another_concept(tmp_path):
    repo = _repo(tmp_path)
    web = client()
    screens = [{"name": n, "path": p, "shots": {}, "findings": [], "kept": {}} for n, p in (("Home", "/"), ("Band", "/b"))]
    with patch.object(ui_improve, "RUNS", tmp_path / "runs"), patch.object(ui_improve, "launch") as launch, \
         patch.object(query, "current_repo", return_value=repo), \
         patch.object(ui_candidates, "current_repo", return_value=repo):
        head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, "run-0001"), {
            "id": "run-0001", "created": 0, "state": "running", "phase": "shoot", "screens": screens,
            "base": head.strip(), "branch": "main"})
        url = "/api/ui/runs/run-0001/candidates"
        assert web.post(url, json={"screen": "Home"}).status_code == 409   # the diagnosis is not done
        ui_improve.update(repo.name, "run-0001", state="done", phase="done")
        assert web.post(url, json={"screen": "Nope"}).status_code == 400
        assert web.post(url, json={"screen": "Home", "depth": "loud"}).status_code == 400
        for bad in ([], ["Home", "Home"], ["Home", "Nope"]):
            assert web.post(url, json={"screens": bad}).status_code == 400
        assert web.post(url + "/more").status_code == 409   # no set yet
        got = web.post(url, json={"screens": ["Band", "Home"], "depth": "restyle"}).json()   # a page from before
        assert got["phase"] == "identity" and got["candidates"]["depth"] == "recompose" and launch.call_count == 1
        assert got["candidates"]["screens"] == ["Band", "Home"]   # changed together, in the order picked
        assert [s["name"] for s in ui_candidates.screens_of(got)] == ["Band", "Home"]
        assert web.post(url, json={"screen": "Home"}).status_code == 409   # still building
        ui_improve.update(repo.name, "run-0001", state="done", phase="done", candidates={
            **got["candidates"], "items": [{"id": 1, "preset": "hierarchy", "state": "done"}], "focus": 1})
        assert web.post(url, json={"screen": "Home"}).status_code == 409   # one set a diagnosis
        more = web.post(url + "/more").json()
        assert more["candidates"]["focus"] is None   # refining one, another concept goes back to comparing
        assert more["phase"] == "build" and more["candidates"]["items"][-1]["preset"] == "concept"
        assert "different from every earlier candidate" in ui_candidates.aim(more["candidates"]["items"][-1])
        assert launch.call_count == 2
        pin = {"side": "after", "width": 1920, "x": 0.5, "y": 0.5, "note": " bigger "}
        assert web.post(url + "/1/revise", json={"text": "x"}).status_code == 409   # still building
        ui_improve.update(repo.name, "run-0001", state="done", phase="done", candidates={
            **more["candidates"], "items": [{"id": 1, "preset": "hierarchy", "state": "done", "commit": "c1"},
                                            {"id": 2, "preset": "concept", "state": "queued"}]})
        assert web.post(url + "/2/revise", json={"text": "x"}).status_code == 409   # not built yet
        assert web.post(url + "/1/revise", json={"text": "  "}).status_code == 400   # nothing asked
        assert web.post(url + "/1/revise", json={"pins": [{**pin, "width": 999}]}).status_code == 400
        assert web.post(url + "/1/revise", json={"pins": [{**pin, "x": 1.5}]}).status_code == 422
        assert web.post(url + "/1/revise", json={"pins": [{**pin, "screen": "Nope"}]}).status_code == 400
        assert web.post(url + "/1/revise", json={"text": "x", "screen": "Nope"}).status_code == 400
        got = web.post(url + "/1/revise", json={"pins": [pin]}).json()
        item = got["candidates"]["items"][0]
        assert item["state"] == "revise" and item["from"] == "c1" and launch.call_count == 3
        assert item["request"] == {"text": "", "pins": [{**pin, "note": "bigger", "screen": ""}], "targets": [],
                                   "screen": "", "scope": "current", "deep": False}


def test_the_depth_is_picked_after_the_diagnosis_once_and_a_stop_asks_it_again(tmp_path):
    repo = _repo(tmp_path)
    web, url = client(), "/api/ui/runs/run-0001"
    with patch.object(ui_improve, "RUNS", tmp_path / "runs"), patch.object(ui_improve, "launch") as launch, \
         patch.object(query, "current_repo", return_value=repo), \
         patch.object(ui_candidates, "current_repo", return_value=repo), \
         patch.object(ui_improve, "current_repo", return_value=repo):
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, "run-0001"), {
            "id": "run-0001", "created": 0, "state": "running", "phase": "critique", "screens": [],
            "candidates": {"screens": ["Home"], "depth": "", "identity": "", "items": []}})
        assert web.put(url + "/candidates/depth", json={"depth": "fresh"}).status_code == 409   # not asked yet
        ui_improve.update(repo.name, "run-0001", state="waiting", phase="depth")
        assert web.put(url + "/candidates/depth", json={"depth": "loud"}).status_code == 400
        stopped = web.post(url + "/cancel").json()
        assert stopped["stopped"]["detail"] == "깊이를 고르기 전에 멈췄다"
        assert web.post(url + "/resume").json()["state"] == "waiting" and launch.call_count == 0
        got = web.put(url + "/candidates/depth", json={"depth": "full"}).json()   # a page from before
        assert (got["phase"], got["candidates"]["depth"], launch.call_count) == ("identity", "fresh", 1)
        assert web.put(url + "/candidates/depth", json={"depth": "polish"}).status_code == 409   # once


def test_a_restored_round_takes_back_the_folded_actions_its_tree_has(tmp_path):
    from types import SimpleNamespace

    repo = _repo(tmp_path)
    shas = []
    for text in ("menu\n", "no menu\n"):
        (repo / "index.html").write_text(text, encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", text.strip()], check=True)
        shas.append(subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                                   text=True).stdout.strip())
    menu = [{"action": 1, "opener": "label:Menu"}]
    item = {"id": 1, "preset": "concept", "folded": [], "request": {"back": 0}, "rounds": [
        {"commit": shas[0], "summary": "s0", "answers": [], "folded": menu},
        {"commit": shas[1], "summary": "s1", "answers": [], "folded": []}]}
    w = SimpleNamespace(repo=repo, rid="run-0001", note=lambda **fields: {"candidates": fields["candidates"]})
    _, item = ui_candidates.restored(w, {"candidates": {"items": [item]}}, item, repo)
    assert item["folded"] == menu and (repo / "index.html").read_text(encoding="utf-8") == "menu\n"


def test_the_person_confirms_the_action_marks_with_the_concepts_changed_where_they_chose(tmp_path):
    repo = _repo(tmp_path)
    web, url = client(), "/api/ui/runs/run-0001/candidates/concepts"
    action = {"id": 1, "do": "Sign out", "keys": ["href:/out"]}
    concept = {"name": "c1", "line": "l", "label": "l"}
    with patch.object(ui_improve, "RUNS", tmp_path / "runs"), patch.object(ui_improve, "launch") as launch, \
         patch.object(query, "current_repo", return_value=repo), \
         patch.object(ui_candidates, "current_repo", return_value=repo), \
         patch.object(ui_improve, "current_repo", return_value=repo):
        ui_improve.improvement.atomic(ui_improve.file_of(repo.name, "run-0001"), {
            "id": "run-0001", "created": 0, "state": "waiting", "phase": "presets",
            "screens": [{"name": "Home", "composition": {"wrong": True, "label": "c", "why": "y", "actions": [action]}}],
            "candidates": {"screens": ["Home"], "depth": "fresh", "identity": "", "items": [], "concepts": [concept],
                           "marks": {"1": "keep"}}})
        assert web.post(url, json={"marks": {"1": "maybe"}}).status_code == 400
        assert web.post(url, json={"marks": {}}).status_code == 400   # every action keeps a mark
        got = web.post(url, json={"marks": {"1": "hide"}}).json()
        assert got["candidates"]["marks"] == {"1": "hide"} and got["phase"] == "build" and launch.call_count == 1
        assert [i["concept"]["name"] for i in got["candidates"]["items"]] == ["c1"]


def test_a_reference_page_is_shot_at_pc_and_phone_and_one_that_fails_keeps_its_reason(tmp_path, monkeypatch):
    """The browser is real; the reference site is a local page, and the failing one a closed port."""

    import functools
    import http.server
    import threading
    from types import SimpleNamespace

    for name in ("HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "index.html").write_text("<h1>A reference</h1>", encoding="utf-8")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(
        http.server.SimpleHTTPRequestHandler, directory=str(tmp_path / "site")))
    with serving(server):
        concepts = [{"name": "c1", "references": [{"url": f"http://127.0.0.1:{server.server_port}/", "take": "t"},
                                                  {"url": "http://127.0.0.1:1/", "take": "t"}]}]
        found = ui_candidates.referenced(SimpleNamespace(phase="", halt=threading.Event()), concepts, tmp_path / "refs")
        stopped = threading.Event()
        stopped.set()   # a stop or a restart before the pages: none is opened, and the run stops
        with pytest.raises(ui_improve.refactor.Stop):
            ui_candidates.referenced(SimpleNamespace(phase="", halt=stopped), concepts, tmp_path / "halted")
    shot, refused = found[0]["references"]
    assert sorted(shot["shots"]) == ["1920", "375"] and "fault" not in shot
    widths = {k: int.from_bytes(ui_improve.Path(p).read_bytes()[16:20], "big") for k, p in shot["shots"].items()}
    assert widths == {"1920": 1920, "375": 375}
    # Each width that failed is named: one that loads at one width only keeps that picture beside the other's fault.
    assert refused["shots"] == {} and refused["fault"].startswith("1920px — Error") and " · 375px — Error" in refused["fault"]
    assert not list((tmp_path / "halted").iterdir())
