"""Greenfield native boards use the same identification, adoption and critique path as the web."""
import json
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from main import oneshot
from main import oneshot_critique as critique, oneshot_front as front, oneshot_front_build as build
from main import oneshot_spec, oneshot_ui as bridge, oneshot_ui_text as design
from main import ui_browser, ui_candidates, ui_consistency, ui_improve, ui_mockup_studio, ui_page_audit
from oneshot_fixtures import o
from test_main import no_machine_settings  # noqa: F401
from test_oneshot_front import head
from test_oneshot_spec import world  # noqa: F401
from test_oneshot_ui_reuse import PNG, _concepts_reply, _seed_board

ALL = ["webapp", "android", "desktop"]
PLACES = {"android": ("screen", "overlay"), "desktop": ("window", "dialog"), "webapp": ("/", "/settings")}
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


@pytest.mark.parametrize("kinds", [["android"], ["desktop"], ["android", "desktop"], ALL])
def test_native_board_to_approved_build_and_critique(world, tmp_path, monkeypatch, kinds):  # noqa: F811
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
    oneshot_spec.saved("budget", oneshot={
        "intent": {"kind": kinds[0], "kinds": kinds}, "profile": profile, "features": features, "inventory": ["M1"],
        "design": {"api": [{"method": "get", "path": "/books/{id}"}]}, "stack": []})
    with patch.object(ui_improve, "launch") as launch:
        result = front.submit_board("budget", front.Board(frequency=frequency, first_screen=first))
    repo, run = launch.call_args.args
    meta, rid = run["oneshot"], run["id"]
    assert result["stage"] == "r2" and o()["ui_run"] == rid and meta["first_screen"] == first
    assert meta["kinds"] == kinds and meta["core_parts"] == ["M1"]
    assert meta["api_ops"] == (["GET /books/{id}"] if "webapp" in kinds else [])

    def ask(w, run, phase, prompt, block, shape, images, **kwargs):
        assert phase == "identity" and block == "ui-concepts" and not images
        assert all(k in prompt for k in kinds) and "parts: M1" in prompt
        return shape(proposed(kinds))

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
    with patch.object(build, "begin") as begin:
        bridge.adopt_ui("budget", bridge.AdoptUi(rid=rid, cid=1))
    begin.assert_called_once_with("budget")
    spec = oneshot_spec.spec_of("budget")
    adopted = spec["oneshot"]["front"]
    assert not adopted["mocks"] and adopted["ui_improve"]["kinds"] == kinds
    assert head(world) == o()["front_head"] != o()["built_head"]
    docs = world / "docs/design"
    index = (docs / "screens.md").read_text(encoding="utf-8")
    system = json.loads((docs / "design-system.json").read_text(encoding="utf-8"))
    assert system["tokens"] == TOKENS
    if len(kinds) > 1:
        assert set(system["kind_contracts"]) == set(kinds)
        for k in kinds:
            assert k in system["kind_contracts"][k]["shell"]["nav"]
        del adopted["mocks"]  # Runs adopted before the empty mocks field was added.
    with patch.object(build.oneshot_build, "toolchain_text", return_value="test tools"):
        prompt = build.front_text(spec)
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


def test_consumer_craft_is_in_every_build_prompt_and_grades_visible_evidence():
    for kind in [*ALL, "kinds"]:
        assert "## Consumer craft & motion" in oneshot.prompt("build-front", kind)
    rubric = oneshot.prompt("critic")
    for rule in ("reflex", "purpose", "SVG", "35%", "근거 검증", "invented statistics"):
        assert rule in rubric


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
