"""Greenfield native boards use the same identification, adoption and critique path as the web."""
import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from common import errorlog
from main import oneshot
from main import oneshot_critique as critique, oneshot_front as front, oneshot_front_build as build
from main import oneshot_spec, oneshot_ui as bridge, oneshot_ui_text as design
from main import ui_browser, ui_candidates, ui_consistency, ui_improve, ui_mockup_studio, ui_page_audit, ui_sessions
from oneshot_fixtures import git, o, write
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_critique import critic, ruling, said
from test_oneshot_front import FREQUENCY, head
from test_oneshot_kinds_critique import kinds as mixed_run  # noqa: F401
from test_oneshot_spec import world  # noqa: F401
from test_oneshot_ui_reuse import PNG, _concepts_reply, _seed_board

ALL = ["webapp", "android", "desktop"]
PLACES = {"android": ("screen", "overlay"), "desktop": ("window", "dialog"), "webapp": ("/", "/settings")}
OVERLAY = "android.permission.SYSTEM_ALERT_WINDOW"
TOKENS = '<style id="ui-design-tokens">:root{--ui-accent:blue}</style>'


def board(kinds):
    def feature(fid, freq, platforms):
        return {"id": fid, "name": fid, "why": "원하는 책을 찾는다", "parts": ["M1"], "class": freq,
                **({"kinds": platforms} if len(kinds) > 1 else {})}

    features = [feature("read", "every", kinds), feature("export", "rarely", kinds),
                feature("hidden", "never", kinds)]
    if "android" in kinds:
        features.append(feature("dev-debug", "rarely", ["android"]))
    return features, {f["id"]: f["class"] for f in features}


def proposed(kinds):
    screens = []
    for kind in ("android", "webapp", "desktop"):
        if kind not in kinds:
            continue
        for idx, place in enumerate(PLACES[kind]):
            ids = ["read"] if not idx else ["export"]
            if kind == "android" and idx:
                ids.append("dev-debug")
            screens.append({"name": f"{kind}-{idx}", "purpose": "고급 설정" if idx else "책을 읽는다",
                            "primary": not idx, "features": ids, "path" if kind == "webapp" else "surface": place,
                            **({"kind": kind} if len(kinds) > 1 else {})})
    return _concepts_reply(screens)


@pytest.mark.parametrize("kinds,again,close_error", [
    (["android"], None, None), (["desktop"], None, None), (["android", "desktop"], None, None), (ALL, None, None),
    (["android", "desktop"], "r3", None), (["android", "desktop"], "retry", None), (["android", "desktop"], "repeat", None),
    (["android"], None, RuntimeError("close failed")),
])
def test_native_board_to_approved_build_and_critique(world, tmp_path, monkeypatch, kinds, again, close_error):  # noqa: F811
    _seed_board(world, tmp_path, monkeypatch)
    features, frequency = board(kinds)
    profile = {k: v for k, v in o()["profile"].items() if k != "responsive"}
    if "android" in kinds:
        profile["device"] = "medium-phone"
    if "desktop" in kinds:
        profile["window"] = "1280x800"
    if "webapp" in kinds:
        profile["responsive"] = "desktop-mobile"
    first = {k: f"{k}에서 읽기" for k in kinds} if len(kinds) > 1 else "책을 읽는다"
    requirements = [{"id": "R1", "text": "다른 앱 위에 독서 도구를 띄운다", "capability": {"permission": OVERLAY}}]
    oneshot_spec.saved("budget", requirements=requirements if "android" in kinds else [], oneshot={
        "intent": {"kind": kinds[0], "kinds": kinds}, "profile": profile, "features": features, "inventory": ["M1"],
        "design": {"api": [{"method": "get", "path": "/books/{id}"}]}, "stack": []})
    sliced = again in ("retry", "repeat")
    if sliced:
        branch = "oneshot-initial-screen"
        assert not oneshot_spec.specs.sh(["git", "switch", "-c", branch], world).returncode
        screen = {"head": head(world), "branch": branch, "gate": "pytest", "contract": ["tests/test_api.py"]}
        oneshot_spec.saved("budget", branch="", oneshot={"screen": screen, "slices": [{"id": "S1", "status": "merged"}]})
    if again:
        (world / "previous-ui.txt").write_text("이전 화면", encoding="utf-8")
        previous = oneshot_spec.commit("budget", world, ["previous-ui.txt"], "Build previous screens")
        assert previous and previous != o()["built_head"]
        oneshot_spec.saved("budget", oneshot={"stage": "r3", "front_built_head": previous})
        if again == "retry":
            (world / "retry.txt").write_text("pending checks", encoding="utf-8")
            previous = oneshot_spec.commit("budget", world, ["retry.txt"], "Retry screen build")
            assert previous != o()["front_built_head"]
            oneshot_spec.saved("budget", oneshot={"stage": "build-front", "stopped": {"reason": "gate"}})
        assert bridge.redesign("budget")["stage"] == "board" and head(world) == previous
        assert o()["redesign_head"] == previous
        if again == "repeat":
            with patch.object(ui_improve, "launch"):
                assert front.submit_board("budget", front.Board(frequency=frequency, first_screen=first))["stage"] == "r2"
            assert not o()["front_head"] and not o()["front_built_head"]
            with patch.object(ui_improve, "removed"):
                assert bridge.redesign("budget")["stage"] == "board"
            assert o()["redesign_head"] == previous
    with patch.object(ui_improve, "launch") as launch:
        result = front.submit_board("budget", front.Board(frequency=frequency, first_screen=first))
    repo, run = launch.call_args.args
    meta, rid = run["oneshot"], run["id"]
    if sliced:
        assert run["branch"] == meta["branch"] == branch and not oneshot_spec.raw("budget")["branch"]
        assert o()["screen"] == screen and o()["built_head"] == screen["head"]
    assert result["stage"] == "r2" and o()["ui_run"] == rid and meta["first_screen"] == first
    assert meta["kinds"] == kinds and meta["core_parts"] == ["M1"]
    assert meta.get("android_permissions", []) == ([OVERLAY] if "android" in kinds else [])
    assert meta["api_ops"] == (["GET /books/{id}"] if "webapp" in kinds else [])

    art = dict(surface_mode="read", protagonist_action="본문을 먼저 읽고 예시 선택은 작게 둔다",
               aesthetic_thesis="활판 인쇄를 닮은 먹빛 본문과 넓은 책 여백")

    def ask(w, run, phase, prompt, block, shape, images, **kwargs):
        assert phase == "identity" and block == "ui-concepts" and not images
        assert all(k in prompt for k in kinds) and "parts: M1" in prompt
        example = ui_candidates.refactor.fenced(block, prompt)["concepts"][0]
        assert art.keys() <= example.keys()
        assert all(word in prompt for word in ("operate", "read", "persuade", "experience", "Originality", "Design Quality"))
        reply = proposed(kinds)
        reply["concepts"][0].update(art)
        return shape(reply)

    worker = SimpleNamespace(repo=repo, rid=rid, halt=threading.Event(),
                             note=lambda **kw: ui_improve.update(repo.name, rid, **kw))
    with patch.object(ui_improve, "asked", ask), patch.object(ui_candidates, "referenced", lambda w, c, f: c), \
         patch.object(ui_candidates.ui_references, "curate_references", lambda w, r, s, c, *a, **kw: c):
        run = ui_candidates.identified(worker, run)
    assert run["phase"] == "presets" and run["state"] == "waiting"
    views = {}
    for i, s in enumerate(run["screens"], 1):
        kind = s["kind"]
        assert s["oneshot_kind"] == kind
        context = design.studio_context(meta, s)
        assert (first[kind] if isinstance(first, dict) else first) in context
        if kind == "webapp":
            assert "size" not in s and "native_surface" not in s
        else:
            assert s["size"] == ([390, 844] if kind == "android" else [1280, 800])
            assert "×".join(map(str, s["size"])) in context and "parts: M1" in context
            assert s["native_surface"] == PLACES[kind][not s["primary"]]
            assert s["surface"] == ("app" if s["primary"] else "standalone")
        html = tmp_path / f"{i}.html"
        html.write_text(TOKENS + f'<nav data-ui-shell="nav">{kind}</nav>', encoding="utf-8")
        shots = {}
        for width in (1920, 375):
            p = tmp_path / f"{i}-{width}.png"
            p.write_bytes(PNG)
            shots[str(width)] = str(p)
        views[s["name"]] = dict(mockup=str(html), shots=shots, findings=[])
    item = dict(id=1, preset="concept", concept=run["candidates"]["concepts"][0], state="done", views=views,
                mockups={name: v["mockup"] for name, v in views.items()}, shots=next(iter(views.values()))["shots"])
    ui_improve.update(repo.name, rid, state="done", phase="done", candidates={**run["candidates"], "items": [item]})
    with (patch.object(build, "begin") as begin, patch.object(errorlog, "record") as log,
          patch.object(ui_sessions, "invalidate", side_effect=close_error) as invalidate):
        bridge.adopt_ui("budget", bridge.AdoptUi(rid=rid, cid=1))
    invalidate.assert_called_once_with(repo.name, rid)
    if close_error:
        log.assert_any_call("ui-adopt-invalidate", close_error, repo="budget", run=rid)
    begin.assert_called_once_with("budget")
    spec = oneshot_spec.spec_of("budget")
    adopted = spec["oneshot"]["front"]
    assert isinstance(adopted["ui_improve"]["adopted_at"], float) and adopted["ui_improve"]["adopted_at"] > 0
    assert not adopted["mocks"] and adopted["ui_improve"]["kinds"] == kinds
    assert head(world) == o()["front_head"] != o()["built_head"]
    if again:
        assert not o().get("redesign_head") and (world / "previous-ui.txt").is_file()
        assert oneshot_spec.specs.sh(["git", "rev-parse", "HEAD^"], world).stdout.strip() == previous
    docs = world / "docs/design"
    index = (docs / "screens.md").read_text(encoding="utf-8")
    heading = "## 아트 디렉션 및 핵심 과업"
    assert index.index("채택 후보") < index.index(heading) < index.index("## 화면 목록")
    assert heading not in design.frontend_markdown(spec, {"id": 2}, adopted, {})
    system = json.loads((docs / "design-system.json").read_text(encoding="utf-8"))
    assert system["tokens"] == TOKENS
    if len(kinds) > 1:
        assert set(system["kind_contracts"]) == set(kinds)
        for k in kinds:
            assert k in system["kind_contracts"][k]["shell"]["nav"]
        del adopted["mocks"]  # Runs adopted before the empty mocks field was added.
    with patch.object(build.oneshot_build, "toolchain_text", return_value="test tools"):
        prompt = build.front_text(spec)
    assert all(value in index and value in prompt for value in art.values())
    assert "docs/design/design-system.json" in prompt and "`hidden`" in prompt
    for rule in ("Consumer craft & motion", "ImageVector", "AnimatedContent", "SizeTransform", "spring",
                 "reduced motion", "feature:<id>", "후보 탐색", "4.5:1", "pinned contract tests"):
        assert rule in prompt
    if "android" in kinds:
        assert "navigationBarsPadding()" in prompt and "450dpi+" in prompt
    if "desktop" in kinds:
        assert "DPI-aware" in prompt
    expected = set()
    for k in kinds:
        one = build.as_kind(spec, k) if len(kinds) > 1 else spec
        assert one["oneshot"]["front"]["ui_improve"] == adopted["ui_improve"]
        pictures, missing = critique.pictures(one, 1)
        assert missing and "N-1920.png" in critique.critique_text(one, {"findings": []}, pictures)
        refs = set()
        for s in one["oneshot"]["front"]["screens"]:
            sid = s["id"]
            assert ("route" in s) == (k == "webapp")
            assert f"mock/{sid}.html" in prompt and f"mock/{sid}.html" in index
            for width in {"android": [375], "desktop": [1920], "webapp": [1920, 375]}[k]:
                shot = f"{sid}-{width}.png"
                assert shot in prompt and shot in index
                refs.add(shot[1:])
                expected.add(shot)
        assert {p.name for p in pictures} == refs
    assert {p.name for p in (docs / "shots").iterdir()} == expected


def test_each_kind_critic_sees_owner_exclusions_and_rulings_after_adoption(mixed_run, tmp_path):  # noqa: F811
    ui = {"adopted_at": 10, "run_id": "adopted", "design_system": "docs/design/design-system.json"}
    spec = oneshot_spec.saved("budget", oneshot={
        "front": {**o()["front"], "ui_improve": ui}, "source_exclusions": [{"ts": 1, "terms": ["제외한 제공처"]}]},
        escalations=[ruling(9, "old decision"), ruling(10, "책바다는 조회 전용")])
    for name in ("1-375.png", "2-1920.png"):
        (tmp_path / name).write_bytes(PNG)
    heard, asking = critic(said(), said())
    with asking, patch.object(critique, "ADOPTED_SHOT", lambda repo, rid, name: tmp_path / name):
        critique.critique("budget")
        critique.critique("budget")
    assert len(heard) == 2
    for (_, text, images), name in zip(heard, ("1-375.png", "2-1920.png")):
        assert name in {p.name for p in images}
        assert text.startswith(oneshot_spec.exclusions.prompt(spec["oneshot"])) and "제외한 제공처" in text
        assert "old decision" not in text and "supersede any conflicting control, label" in text
        assert "NEVER flag compliance with these rulings as a defect" in text
        assert text.index("N-375.png") < text.index("책바다는 조회 전용") < text.index("Judge the built frontend")


@pytest.mark.parametrize("blocked", ["dirty", "off-lineage"])
def test_redesign_does_not_advance_to_an_untrusted_head(world, tmp_path, monkeypatch, client, blocked):  # noqa: F811
    _seed_board(world, tmp_path, monkeypatch)
    base = head(world)
    (world / "retry.txt").write_text("pending checks", encoding="utf-8")
    current = oneshot_spec.commit("budget", world, ["retry.txt"], "Retry")
    assert current and current != base
    if blocked == "dirty":
        (world / "retry.txt").write_text("uncommitted", encoding="utf-8")
        anchor = base
    else:
        # A sibling commit has the same parent but is not an ancestor of the retry.
        anchor = oneshot_spec.specs.sh(["git", "commit-tree", "HEAD^{tree}", "-p", base, "-m", "other"], world).stdout.strip()
        assert anchor and anchor != current
    oneshot_spec.saved("budget", oneshot={"stage": "build-front", "redesign_head": anchor, "ui_run": "previous"})
    before = oneshot_spec.raw("budget")
    with patch.object(bridge, "cancel_run") as cancel:
        response = client.post(REDESIGN, json={})
    if blocked == "dirty":
        assert response.status_code == 409 and "커밋되지 않은 변경" in response.json()["detail"]
        cancel.assert_not_called()
        assert oneshot_spec.raw("budget") == before
        assert (world / "retry.txt").read_text(encoding="utf-8") == "uncommitted"
    else:
        assert response.status_code == 200 and response.json()["stage"] == "board"
    assert o()["redesign_head"] == anchor and head(world) == current


@pytest.mark.parametrize("screen", ["unsliced", "current", "stale"])
@pytest.mark.parametrize("dirty", [False, True])
def test_resume_reanchors_redesign_before_adoption(world, tmp_path, monkeypatch, screen, dirty):  # noqa: F811
    _seed_board(world, tmp_path, monkeypatch)
    anchor = head(world)
    oneshot_spec.saved("budget", oneshot={"redesign_head": anchor})
    with patch.object(ui_improve, "launch") as launch:
        front.submit_board("budget", front.Board(frequency={**FREQUENCY, "export": "never"}, first_screen="지출 기록"))
    repo, run = launch.call_args.args
    reply = _concepts_reply()
    html, shot = tmp_path / "mock.html", tmp_path / "shot.png"
    html.write_text(TOKENS + "<main>지출 기록</main>", encoding="utf-8")
    shot.write_bytes(PNG)
    name = reply["screens"][0]["name"]
    item = dict(id=1, state="done", concept=reply["concepts"][0], mockups={name: str(html)},
                shots={str(width): str(shot) for width in ui_improve.SEEN})
    ui_improve.update(repo.name, run["id"], state="done", phase="done", screens=reply["screens"],
                      candidates={**run["candidates"], "screens": [name], "items": [item]})
    choice = bridge.AdoptUi(rid=run["id"], cid=1)

    retry = world / "retry.txt"
    retry.write_text("retry", encoding="utf-8")
    current = oneshot_spec.commit("budget", world, [retry.name], "Retry screen build")
    assert current and current != anchor
    if screen != "unsliced":
        lane = {"head": current if screen == "current" else anchor, "branch": oneshot.BRANCH, "gate": "pytest"}
        oneshot_spec.saved("budget", oneshot={"screen": lane, "slices": [{"id": "S1", "status": "merged"}]})
    with patch.object(build, "begin") as begin:
        bridge.adopt_ui("budget", choice)
        stopped = o()["stopped"]
        assert o()["stage"] == "r2" and stopped["reason"] == "gate" and "[재개]" in stopped["detail"]
        assert o()["redesign_head"] == anchor and head(world) == current
        begin.assert_not_called()

        oneshot_spec.resume("budget")
        resumed = o()
        assert not resumed.get("stopped") and resumed["redesign_head"] == current
        if screen == "unsliced":
            assert not resumed.get("screen")
        else:
            assert resumed["screen"] == {**lane, "head": current}
        if dirty:
            retry.write_text("uncommitted", encoding="utf-8")
        bridge.adopt_ui("budget", choice)
        if dirty:
            begin.assert_not_called()
            assert o()["stage"] == "r2" and o()["stopped"]["reason"] == "gate"
            assert "커밋하지 않은 변경" in o()["stopped"]["detail"] and head(world) == current
            assert retry.read_text(encoding="utf-8") == "uncommitted"
            return
        begin.assert_called_once_with("budget")
    assert o()["stage"] == "build-front" and not o().get("redesign_head")
    assert head(world) == o()["front_head"] and git(world, "rev-parse", "HEAD^") == current
    files = git(world, "diff", "--name-only", current, "HEAD").splitlines()
    assert "docs/design/frontend.md" in files and "docs/design/design-system.json" in files


@pytest.mark.parametrize("kinds", [["android"], ["android", "desktop"]])
def test_android_overlay_requires_approved_permission(kinds):
    features, frequency = board(kinds)
    spec = {"repo": "budget", "oneshot": {"intent": {"kind": "android", "kinds": kinds}, "features": features}}
    meta = bridge.payload(spec, frequency, "책을 읽는다")
    assert meta["android_permissions"] == []
    prompt = design.concept_text(meta, concepts=2, limits="", labelled="")
    assert '"screen"' in prompt and "in-app bottom sheets" in prompt
    assert "overlay is FORBIDDEN" in prompt and "SYSTEM_ALERT_WINDOW" in prompt
    if "desktop" in kinds:
        assert "always-on-top" in prompt and "notification-area" in prompt
    reply = proposed(kinds)
    with pytest.raises(ValueError, match="SYSTEM_ALERT_WINDOW"):
        design.validate_screens(reply, meta)
    allowed = dict(meta, android_permissions=[OVERLAY])
    assert design.validate_screens(reply, allowed)[1]["surface"] == "overlay"
    assert "overlay is FORBIDDEN" not in design.concept_text(allowed, concepts=2, limits="", labelled="")
    del allowed["android_permissions"]  # Earlier runs did not record permissions.
    assert design.validate_screens(reply, allowed)[1]["surface"] == "overlay"
    reply["screens"][1]["surface"] = "screen"
    assert design.validate_screens(reply, meta)[1]["surface"] == "screen"


def test_consumer_craft_is_in_every_build_prompt_and_grades_visible_evidence():
    for kind in [*ALL, "kinds"]:
        assert "## Consumer craft & motion" in oneshot.prompt("build-front", kind)
    rubric = oneshot.prompt("critic")
    for rule in ("reflex", "purpose", "SVG", "Mental-Model Check", "Elevation-Friendly Rule", "근거 검증", "invented statistics"):
        assert rule in rubric
    assert "35%" not in rubric


@pytest.mark.parametrize(("index", "change", "error"), [
    (0, {"features": ["read", "export"]}, "rarely"), (0, {"features": []}, "every"),
    (0, {"features": ["read", "hidden"]}, "never"), (0, {"primary": False}, "primary"),
    (0, {"surface": "window"}, "surface"), (4, {"surface": "dialog"}, "window"),
    (5, {"features": ["export", "dev-debug"]}, "dev-debug"), (1, {"features": ["dev-debug"]}, "export"),
    (1, {"purpose": "내보내기"}, "dev-debug"), (1, {"kind": "other"}, "kind"),
    (3, {"path": "/books/123"}, "API"), (3, {"path": "/"}, "경로"),
    (3, {"name": "android-1"}, "이름"), (3, {"purpose": "x" * 301}, "purpose"),
])
def test_screen_rules_are_scoped_to_each_platform(index, change, error):
    features, frequency = board(ALL)
    meta = dict(shape="kinds", kinds=ALL, features=features, frequency=frequency, api_ops=["GET /books/{id}"])
    reply = proposed(ALL)
    reply["screens"][index].update(change)
    with pytest.raises(ValueError, match=error):
        design.validate_screens(reply, meta)


@pytest.mark.parametrize(("kind", "change", "error"), [
    ("desktop", {"surface": "tray"}, "window"), ("android", {"features": ["read", "export"]}, "rarely"),
])
def test_single_native_primary(kind, change, error):
    features, frequency = board([kind])
    reply = proposed([kind])
    reply["screens"][0].update(change)
    with pytest.raises(ValueError, match=error):
        design.validate_screens(reply, dict(shape=kind, features=features, frequency=frequency))


def platform_screen(name, kind, primary=True):
    return dict(name=name, kind=kind, oneshot_kind=kind, primary=primary, shots={}, surface="app",
                size=[390, 844] if kind == "android" else [1280, 800])


def test_consistency_compares_global_tokens_and_platform_shells():
    screens = [platform_screen("A", "android"), platform_screen("B", "android", False),
               platform_screen("C", "desktop"), platform_screen("D", "desktop", False)]

    def view(nav):
        return {"fingerprint": {"1920": dict(tokens={"--ui-accent": "blue"}, shell={"nav_layout": nav})}}

    views = {s["name"]: view("bottom-bar" if s["kind"] == "android" else "left-sidebar") for s in screens}
    assert ui_consistency.audit(screens, views)["ok"]
    views["C"]["fingerprint"]["1920"]["tokens"]["--ui-accent"] = "red"
    views["D"] = view("top-bar")
    issues = ui_consistency.audit(screens, views)["issues"]
    assert [(i["screen"], i["kind"], i["severity"]) for i in issues] == [
        ("C", "tokens", "critical"), ("D", "shell", "critical")]


def test_spread_establishes_the_other_primary_before_its_siblings(tmp_path):
    key = platform_screen("A", "android")
    primary, sibling = platform_screen("C", "desktop"), platform_screen("D", "desktop", False)
    contract = ui_consistency.extract_system_contract(TOKENS + "<nav>mobile</nav>")
    state = dict(contract=contract, keystone_shots={}, completed_screens={}, screen_meta={})
    calls = []

    def turn(phase, screen, prompt, images, previous):
        calls.append(screen["name"])
        assert TOKENS in prompt and "<nav>mobile" not in prompt
        if screen is primary:
            assert "left-sidebar" in prompt
        else:
            assert "<nav>workspace" in prompt
        return {screen["name"]: TOKENS + "<nav>workspace</nav>"}, {}

    batch = [key, sibling, primary]
    studio = SimpleNamespace(state=state, key=key, name="A", draft=tmp_path, screens=batch, batch=batch,
                             item={}, repair_only=False, progressive=True, leads={"A", "C"},
                             refs=[], turn=turn, save=lambda stage: None, w=SimpleNamespace(cancel=lambda: None))
    ui_mockup_studio.Studio.spread(studio, [sibling, primary])
    assert calls == ["C", "D"] and state["kind_contracts"]["desktop"]["tokens"] == TOKENS

    # Adding a screen in a later preview uses the platform shell from the current round.
    del state["kind_contracts"]
    del state["completed_screens"]["D"]
    ui_mockup_studio.Studio.spread(studio, [sibling])
    assert calls == ["C", "D", "D"]


def test_native_audit_measures_real_viewport_and_checks_density():
    def check(browser):
        page = browser.new_page(viewport={"width": 390, "height": 844})
        try:
            phone = platform_screen("Phone", "android")
            page.set_content('<main><button style="height:42px">Read</button><input style="font-size:14px"></main>')
            m = ui_page_audit.audit_page(page, phone, 1920)
            assert {"undersized-touch-target", "undersized-ui-text"} <= {i["rule"] for i in m["craft"]}
            assert "blank-canvas" in {i["rule"] for i in m["floor"]}
            page.set_viewport_size({"width": 1280, "height": 800})
            page.set_content('<main>' + '<button style="height:90px;width:45%">Read</button>' * 2 + '</main>')
            m = ui_page_audit.audit_page(page, platform_screen("Window", "desktop"), 1920)
            assert "stretched-commands" in {i["rule"] for i in m["craft"]}
        finally:
            page.close()
    ui_browser.run(check)


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(bridge.router)
    with TestClient(app) as http:
        yield http


REDESIGN = "/api/oneshot/spec/budget/ui/redesign"


@pytest.mark.parametrize("change", ["same", "empty", "android/Screen.kt", "unverified", "core/shared.kt", "new.py",
                                    "desktop/build.gradle.kts", "off-lineage"])
def test_redesign_carries_only_a_verified_backend_gate(world, tmp_path, monkeypatch, change):  # noqa: F811
    _seed_board(world, tmp_path, monkeypatch)
    base = head(world)
    prev = base
    if change == "off-lineage":
        prev = git(world, "commit-tree", "HEAD^{tree}", "-p", base, "-m", "other")
    elif change == "unverified":
        prev = None
    elif change == "empty":
        git(world, "commit", "--allow-empty", "-m", "unchanged tree")
    elif change != "same":
        write(world, change, "new")
        assert oneshot_spec.commit("budget", world, [change], "pending edit")
    oneshot_spec.saved("budget", oneshot={"stage": "build-front", "front_head": base, "front_built_head": base,
                                         "redesign_head": base, "front_backend_gate_head": prev})
    assert bridge.redesign("budget")["stage"] == "board"
    assert o().get("front_backend_gate_head") is None
    saved = {"head": base, "gate": "pytest", "tests_head": base}
    assert o()["redesign_backend_gate"] == (saved if change in ("same", "empty", "android/Screen.kt") else None)


@pytest.mark.parametrize("stale", [None, "gate", "tests_head"])
def test_repeated_redesign_requires_the_same_backend_evidence(world, tmp_path, monkeypatch, stale):  # noqa: F811
    _seed_board(world, tmp_path, monkeypatch)
    base = head(world)
    saved = {"head": base, "gate": "pytest", "tests_head": base}
    oneshot_spec.saved("budget", oneshot={"stage": "r2", "redesign_backend_gate": saved,
                                         **({stale: "different"} if stale else {})})
    assert bridge.redesign("budget")["stage"] == "board"
    assert o()["redesign_backend_gate"] == (None if stale else saved)


@pytest.mark.parametrize("stage", ["r2", "build-front", "critique", "phone", "pc", "r3"])
def test_redesign_only_retires_the_screen_work(world, tmp_path, monkeypatch, client, stage):  # noqa: F811
    _seed_board(world, tmp_path, monkeypatch)
    monkeypatch.setattr(bridge.channels, "repo_for", lambda name: None)  # Same fallback as prepare_run.
    kinds = ["android", "desktop"]
    features, frequency = board(kinds)
    first = {k: f"{k}에서 읽기" for k in kinds}
    base = head(world)
    pins = [{"head": base, "contract": ["tests/test_api.py"]}]
    screen = {"head": base, "branch": oneshot.BRANCH, "pins": pins, "tests_head": base,
              "gate": "pytest", "contract": ["tests/test_api.py"]}
    spec = oneshot_spec.saved("budget", oneshot={
        "intent": {"kind": kinds[0], "kinds": kinds}, "features": features, "frequency": frequency,
        "first_screen": first, "design": {"modules": ["M1"]}, "stack": ["Compose"], "inventory": ["M1"],
        "glossary": [{"term": "책", "meaning": "읽을 책"}], "models": {}, "pins": pins, "screen": screen,
        "slices": [{"id": "S1", "status": "merged", "head": base, "pins": pins}]})
    repo, run = bridge.prepare_run("budget", spec, frequency, first)
    rid = run["id"]
    ui_improve.update(repo.name, rid, state="waiting")
    worker = Mock()
    monkeypatch.setitem(ui_improve._workers, (repo.name, rid), worker)
    stopped = {"reason": "gate", "detail": "검토 중단"} if stage in ("build-front", "critique") else None
    oneshot_spec.saved("budget", oneshot={
        "stage": stage, "working": None, "stopped": stopped, "ui_run": rid, "front": {"screens": [{}]},
        "r2": {"round": 1}, "front_head": base, "front_built_head": base, "front_backend_gate_head": base,
        "front_build": {"head": base}, "looks": [{}], "critiques": [{}], "critique_base": 2,
        "critique_bases": {"android": 2}, "r3": {"round": 1}, "fix": "critique", "attempts": 3,
        "device": {"serial": "demo"}, "apks": ["test.apk"], "phone": {"head": base}, "phones": [{}],
        "desktop_build": {"head": base}, "pc": {"head": base}, "pcs": [{}]})
    before = o()
    with patch.object(ui_improve, "removed") as removed:
        response = client.post(REDESIGN, json={})
    assert response.status_code == 200, response.text
    view = response.json()
    assert view["stage"] == "board" and view["board"]["first_screen"] == first
    assert view["board"]["frequency"] == frequency and view["board"]["features"] == features
    worker.cancel.assert_called_once_with()
    removed.assert_called_once_with(repo, rid)
    assert ui_improve.load(repo.name, rid)["stopped"]["reason"] == "cancelled"
    after = o()
    assert after["stage"] == "board" and head(world) == base and not oneshot_spec.specs.dirty(world)
    for key in ("features", "frequency", "first_screen", "slices", "screen", "pins", "tests_head", "built_head",
                "gate", "contract", "inventory", "design", "profile", "intent", "stack", "models", "glossary"):
        assert after[key] == before[key], key
    for key in ("working", "stopped", "front", "r2", "ui_run", "front_head", "front_built_head",
                "front_backend_gate_head", "front_build", "r3", "fix", "device", "apks", "phone", "desktop_build", "pc"):
        assert after.get(key) is None, key
    assert after["looks"] == after["critiques"] == after["phones"] == after["pcs"] == []
    assert after["critique_base"] == after["attempts"] == 0 and after["critique_bases"] == {}


@pytest.mark.parametrize("stage,change", [("r1", {}), ("build", {}), ("done", {}), ("board", {}),
                                          ("r3", {"features": []}), ("critique", {"working": "critique"})])
def test_invalid_redesign_keeps_the_run_untouched(world, tmp_path, monkeypatch, client, stage, change):  # noqa: F811
    _seed_board(world, tmp_path, monkeypatch)
    oneshot_spec.saved("budget", oneshot={"stage": stage, "ui_run": "previous", **change})
    before = oneshot_spec.raw("budget")
    with patch.object(bridge, "cancel_run") as cancel:
        assert client.post(REDESIGN, json={}).status_code == 409
    cancel.assert_not_called()
    assert oneshot_spec.raw("budget") == before
