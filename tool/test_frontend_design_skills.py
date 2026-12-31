"""Frontend routing stays scoped to UI work, including after context compaction."""

from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from agent.chat_events import Event
from main import frontend_design_skills as design, oneshot_critique, oneshot_front_build, refactor, specs, work
from main import ui_improve, ui_mockup_studio, ui_mockups
from main.query import ROOT
from oneshot_fixtures import spec
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_front_build import staged  # noqa: F401
from test_oneshot_spec import world  # noqa: F401
from test_ui_candidates import mockup_run  # noqa: F401


@pytest.fixture(autouse=True)
def no_local_skills(monkeypatch):
    monkeypatch.setattr(design, "DEFAULT_USER_SKILL_ROOTS", ())


def test_curated_skills_follow_platform_and_first_installed_root(tmp_path, monkeypatch):
    roots = (tmp_path / "first", tmp_path / "second")
    for root in roots:
        for slug in ("impeccable", "emil-design-eng", "apple-design", "better-interface", "animate", "mobile-native"):
            (root / slug).mkdir(parents=True)
            (root / slug / "SKILL.md").touch()
        guides = root / "impeccable/reference"
        guides.mkdir()
        for name in ("craft-floor.md", "android.md"):
            (guides / name).touch()
    (roots[0] / "apple-design/SKILL.md").unlink()
    monkeypatch.setattr(design, "DEFAULT_USER_SKILL_ROOTS", roots)
    android = design.discover_skills(["Android", "android"], hub=ROOT)
    assert [(s["slug"], s["file"]) for s in android] == [
        ("interface-design", "SKILL.md"), ("design-pass", "SKILL.md"), ("design-pass", "studio.md"),
        ("impeccable", "SKILL.md"), ("impeccable", "reference/craft-floor.md"),
        ("impeccable", "reference/android.md"), ("emil-design-eng", "SKILL.md"),
        ("apple-design", "SKILL.md"), ("better-interface", "SKILL.md"), ("mobile-native", "SKILL.md")]
    for skill in android:
        base = ROOT / "skills" if skill["source"] == "repo" else roots[skill["slug"] == "apple-design"]
        assert skill["path"] == (base / skill["slug"] / skill["file"]).as_posix()
    web = design.discover_skills(["webapp"], hub=ROOT, user_roots=roots)
    assert {"web-design-guidelines", "animate", "mobile-native"} <= {s["slug"] for s in web}
    assert all(s["file"] != "reference/android.md" for s in web)
    desktop = {s["slug"] for s in design.discover_skills(["desktop"])}
    assert "animate" in desktop and not desktop & {"web-design-guidelines", "mobile-native"}
    assert "mobile-native" not in {s["slug"] for s in design.discover_skills()}


def test_design_context_keeps_the_craft_floor_without_installed_skills(tmp_path):
    text = design.design_context(["webapp"], hub=ROOT, user_roots=())
    assert text.startswith(design.HEADER) and design.has_context(text)
    assert "skills/design-pass/studio.md" in text and "web-design-guidelines/SKILL.md" in text
    assert "Project design contract" not in text
    with patch.object(design.Path, "is_file", side_effect=PermissionError):
        bare = design.design_context(path=tmp_path, hub=tmp_path)
    assert "Routed design skills" not in bare
    for cutoff in ("28–30%", "28%", "30%", "65%", "35%"):
        assert cutoff not in text and cutoff not in bare
    for rule in ("Paid-Consumer Craft & Motion Floor", "Apple Books", "1px/1dp", "User Mental Model First",
                 "open-ended input", "quiet optional helpers", "One Intent, One Home", "intentional negative space",
                 "accidental voids", "One Cohesive World", "size + weight + muted opacity", "tabular-nums", "clipart", "scale(0.97)",
                 "damping=1.0", "cubic-bezier(0.23, 1, 0.32, 1)", "directional gradient shimmer", "reduced motion"):
        assert rule in bare and rule in text


def test_spec_platform_priority_and_normalization():
    intent = {"kinds": [" Android ", "DESKTOP", "android"], "kind": "webapp"}
    ui = {"kinds": ["Desktop"]}
    record = {"oneshot": {"intent": intent, "front": {"ui_improve": ui}}}
    assert design.spec_kinds(record) == ("android", "desktop")
    del intent["kinds"]
    assert design.spec_kinds(record) == ("desktop",)
    del ui["kinds"]
    assert design.spec_kinds(record) == ("webapp",)
    assert design.spec_kinds(None) == design.spec_kinds({}) == ()


def test_oneshot_stage_overrides_all_other_frontend_hints():
    for stage in ("front", "r2", "build-front", "critique", "phone", "pc", "r3"):
        assert design.is_frontend_spec({"oneshot": {"stage": stage}})
    for stage in ("clarify", "tests", "build", "review", "slices", ""):
        assert not design.is_frontend_spec({"oneshot": {"stage": stage}, "goal": "UI", "source": {"kind": "ui"}})


def test_normal_specs_need_ui_evidence_in_the_task(tmp_path):
    (tmp_path / "DESIGN.md").touch()
    assert not design.is_frontend_spec(None, tmp_path)
    assert not design.is_frontend_spec({"goal": "build guide require", "done": ["backend fixtures"]}, tmp_path)
    for kind in ("ui", "ui_improve"):
        assert design.is_frontend_spec({"source": {"kind": kind}})
    assert design.is_frontend_spec({"source": {"focus": "ui"}})
    assert design.is_frontend_spec({"ui_improve": {"run": "r"}})
    assert design.is_frontend_spec({"done": ["Update UI"]})
    assert design.is_frontend_spec({"out": ["src/App.tsx"]})
    for term in ("frontend", "프런트엔드", "프론트엔드", "화면", "UI를", "디자인", "레이아웃", "design-system",
                 "Page.jsx", "App.vue", "View.svelte", "app.css", "index.html", "Jetpack Compose"):
        assert design.is_frontend_spec({"goal": term})


@pytest.mark.parametrize("stage", ["build-front", "build"])
def test_restate_keeps_spec_and_map_scoped_to_stage(tmp_path, stage):
    folder = tmp_path / "docs/design"
    folder.mkdir(parents=True)
    for name in ("design-system.json", "screens.md"):
        (folder / name).touch()
    art = dict(surface_mode="read", protagonist_action="책을 먼저 읽고 예시는 작게", aesthetic_thesis="활판 인쇄의 질감")
    record = {"oneshot": {"stage": stage, "intent": {"kind": "android"}, "front": {"ui_improve": {"concept": art}}}}
    run = work.Run(SimpleNamespace(id="chat", parent_id=None, steer=Mock(return_value=True)))
    run.routed = True
    with (patch.object(specs, "owner", return_value=record), patch.object(specs, "system", return_value="SPEC"),
          patch.object(work.omm_header, "take_due", return_value="MAP")):
        work.restate(tmp_path, run)
    text, = run.chat.steer.call_args.args
    assert "SPEC" in text and text.endswith("MAP")
    for value in art.values():
        assert (value in text) == (stage == "build-front")
    if stage == "build-front":
        assert text.index("SPEC") < text.index(design.HEADER) < text.index("MAP")
        assert "compaction MUST NOT" in text and "48dp" in text
        assert "docs/design/design-system.json" in text and "docs/design/screens.md" in text
        assert not run.routed and run.events[-1]["text"] == "압축 뒤 명세와 프런트엔드 디자인 스킬을 다시 넣었다"
    else:
        assert not design.has_context(text) and run.routed
        assert run.events[-1]["text"] == "압축 뒤 명세를 다시 넣었다"


@pytest.mark.parametrize("area", ["ui", "ui_improve", "refactor"])
def test_only_ui_turns_resteer_on_completed_compaction(tmp_path, monkeypatch, area):
    run = {"id": "run", "spent": {}, "role": {"model": "opus"}, "screens": [{"kind": "desktop"}]}
    if area == "ui":
        run["oneshot"] = {"kinds": ["android"]}
    worker = (refactor.Worker if area == "refactor" else ui_improve.Worker)(tmp_path, run)
    if area == "ui":
        worker.area = area
    chat = SimpleNamespace(id="studio", steer=Mock(return_value=True), say=Mock(return_value=[
        Event("compaction", meta={"phase": "started"}), Event("compaction", meta={"phase": "completed"}),
        Event("done", "ok", {"tokens": {"in": 1, "out": 2}})]))
    monkeypatch.setattr(work, "_runs", {})
    with patch.object(work, "remember"), patch.object(work, "feed"), patch.object(work, "notice"):
        assert refactor._turn(worker, run, "task", "system", tmp_path, tools="", git_check=False, pooled_chat=chat) == "ok"
    events = work._runs[str(tmp_path)].events
    if area == "refactor":
        chat.steer.assert_not_called()
        assert not any(e["kind"] == "tool" for e in events)
    else:
        chat.steer.assert_called_once()
        text, = chat.steer.call_args.args
        assert text.startswith(design.HEADER) and "compaction MUST NOT" in text
        assert ("48dp" if area == "ui" else "DPI") in text
        assert [e["text"] for e in events if e["kind"] == "tool"] == ["압축 뒤 프런트엔드 디자인 스킬을 다시 넣었다"]


@pytest.mark.parametrize("adopted", [False, True])
def test_build_and_fix_each_route_design_once(staged, adopted):  # noqa: F811
    current = spec()
    if adopted:
        current["oneshot"]["front"]["ui_improve"] = {"kinds": ["webapp"]}
    (staged / "DESIGN.md").touch()
    for text in (oneshot_front_build.front_text(current), oneshot_critique.fixing(current, [], "Review")):
        assert text.count(design.HEADER) == 1
        assert "web-design-guidelines/SKILL.md" in text and "`DESIGN.md`" in text


@pytest.mark.parametrize("phase", ["keystone", "fanout", "gate-repair"])
def test_studio_routes_design_only_for_creative_turns(mockup_run, phase):  # noqa: F811
    _, run, worker = mockup_run
    screen = run["screens"][0]
    screen["kind"] = "android"
    studio = ui_mockup_studio.Studio(worker, run, run["candidates"]["items"][0])
    with patch.object(ui_mockups, "generated", return_value={"html": {}}) as generated:
        studio.turn(phase, screen, "Build", [])
    task = generated.call_args.args[4]
    assert task.count(design.HEADER) == (0 if phase == "gate-repair" else 1)
    if phase != "gate-repair":
        assert "48dp" in task and "web-design-guidelines" not in task
