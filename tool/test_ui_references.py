"""Reference selection from concept proposal through builder attachments."""

import base64
import functools
import http.server
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from http_fixture import serving
from main import refactor, ui_candidates as c, ui_improve as ui, ui_references as refs
from test_ui_candidates import concepts


def shots(stem):
    return {str(width): f"{stem}-{width}.png" for width in ui.SEEN}


def screen(n):
    return {"name": str(n), "path": "/", "findings": [], "shots": shots(n)}


def candidate(n, screens):
    return {"id": n, "preset": "concept", "views": {s["name"]: {"shots": shots(f"{n}-{s['name']}")}
                                                     for s in screens}}


def test_overflow_reserves_both_reference_widths_and_round_robins_previous_candidates():
    screens = [screen(i) for i in range(12)]
    previous = [candidate(1, screens)]
    pages = [{"url": f"https://example.org/{n}", "shots": shots(f"ref{n}")} for n in range(2)]
    item = {"preset": "concept", "concept": {"references": pages}}
    images = c.shown(screens, item, previous)
    assert len(set(images)) == len(images) == 24
    assert images[:12] == tuple(Path(s["shots"]["1920"]) for s in screens)
    assert images[16:20] == tuple(Path(f"ref{n}-{w}.png") for w in ui.SEEN for n in range(2))
    assert images[-4:] == tuple(Path(f"1-{n}-1920.png") for n in range(4))
    assert "17. refs https://example.org/0 / 1920px" in refs.attachment_manifest(screens, item, previous)
    build = c.build_text({"candidates": {"identity": "app", "depth": "fresh"}}, screens,
                         {"id": 2, "preset": "concept"}, {}, previous)
    assert "24. earlier 1 / 3 / 1920px" in build and "each attached" not in build
    previous.append(candidate(2, screens))
    mix = c.shown(screens, {"preset": "mix"}, previous)
    assert mix[-8:] == tuple(Path(f"{n}-{i}-1920.png") for i in range(4) for n in (1, 2))
    empty = c.shown(screens, {"concept": {"references": []}}, previous)
    assert len(empty) == 24 and empty[19] == Path("7-375.png")


def test_every_target_precedes_previous_views_at_a_custom_width(monkeypatch):
    monkeypatch.setattr(ui, "SEEN", (1280,))
    screens = [screen(i) for i in range(3)]
    images, _ = refs.allocate_images(screens, {}, [candidate(1, screens)], cap=3)
    assert images == (Path("0-1280.png"), Path("1-1280.png"), Path("2-1280.png"))


def test_small_build_retains_order_and_deduplicates_shared_viewports():
    screens = [screen(0)]
    item = {"concept": {"references": [{"url": "https://example.org", "shots": shots("ref")}]}}
    earlier = [candidate(1, screens)]
    assert c.shown(screens, item, earlier) == tuple(Path(p) for s in ("0", "ref", "1-0") for p in shots(s).values())
    assert not refs.attachment_manifest(screens, item, earlier)
    screens[0]["size"] = [800, 64]
    screens[0]["shots"]["375"] = "0-1920.png"
    assert len(c.shown(screens, item, earlier)) == 5


def directions():
    return refactor.fenced("ui-concepts", concepts("`Home` at `/`"))


@pytest.mark.parametrize("depth", ["polish", ""])
def test_legacy_shape_permits_empty_references_and_validates_optional_fields(depth):
    block = directions()
    first = block["concepts"][0]
    first["references"] = []
    assert c.concept_shape(block, ["Home"], depth=depth) == block
    first["interaction_archetype"] = "x" * 201
    with pytest.raises(ValueError, match="interaction_archetype"):
        c.concept_shape(block, ["Home"], depth=depth)
    del first["interaction_archetype"]
    for invalid in (None, [{"url": "file:///x", "take": "t"}], block["concepts"][1]["references"] * 3):
        first["references"] = invalid
        with pytest.raises(ValueError, match="references"):
            c.concept_shape(block, ["Home"], depth=depth)


@pytest.mark.parametrize("depth", ["fresh", "recompose"])
def test_distinct_structural_analogies_are_required_and_reach_the_builder(depth):
    block = directions()
    with pytest.raises(ValueError) as exc:
        c.concept_shape(block, ["Home"], depth=depth)
    for field in ("interaction_archetype", "analogy_domain", "structural_transfer"):
        assert field in str(exc.value)
    for concept, domain in zip(block["concepts"], ["Field guide", "field   GUIDE"]):
        concept.update(interaction_archetype="triage", analogy_domain=domain,
                       structural_transfer="margin index", references=[])
    with pytest.raises(ValueError, match="analogy_domain"):
        c.concept_shape(block, ["Home"], depth=depth)
    concept["analogy_domain"] = "studio"
    assert c.concept_shape(block, ["Home"], depth=depth) == block
    prompt = c.concept_text([screen(1)], depth)
    assert "without signing in" not in prompt
    assert all(x in prompt for x in ("interaction archetype", "Cross-Domain Structural Transfer",
                                     "Anti-cliché", '"references": []'))
    aim = c.aim({"concept": concept}, True)
    assert all(x in aim for x in ("References: none", "first principles", "studio", "margin index", "triage"))
    del concept["references"]
    assert c.aim({"concept": concept}, True) == aim


def worker():
    return SimpleNamespace(halt=threading.Event(), note=lambda **fields: fields)


@pytest.fixture
def page():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, channel="chromium")
        yield browser.new_page()
        browser.close()


def test_standalone_svg_without_html_body_needs_visible_width(page):
    page.goto('data:image/svg+xml,<svg xmlns="http://www.w3.org/2000/svg" width="80" height="80"/>')
    assert refs.suppress_overlays(page) is False
    assert refs.inspect_capture(page, None, page.url) == []
    page.evaluate("document.documentElement.setAttribute('width', '0')")
    assert refs.inspect_capture(page, None, page.url) == ["blank_or_empty"]


def test_overlays_exclude_backgrounds_portals_and_application_shells(page):
    style = "position:fixed;inset:0;background:white;"
    body = "<main>A substantial article with enough content to read</main>"
    for css in ("pointer-events:none", "z-index:-1", "background:rgba(255,0,0,0)"):
        page.set_content(body + f'<div style="{style}{css}"></div>')
        assert refs.inspect_capture(page, None, page.url) == []
    for content in (body, "Entire application body"):
        page.set_content(f'<div style="{style}">{content}</div>')
        assert refs.inspect_capture(page, None, page.url) == []
    for attributes in ('role="dialog" style="position:fixed;inset:0"', f'style="{style}"'):
        page.set_content(body + f'<div {attributes}>Blocked</div>')
        assert refs.inspect_capture(page, None, page.url) == ["overlay_blocked"]


def test_hidden_cmp_and_fixed_body_survive_suppression(page):
    page.set_content('<body class="cookie-open" style="position:fixed;overflow-y:hidden">'
                     '<div id="cookie" style="display:none;position:fixed"></div><main>Content</main></body>')
    assert refs.suppress_overlays(page) is False
    page.locator("#cookie").evaluate("el => el.style.display = 'block'")
    assert refs.suppress_overlays(page) is True
    assert page.locator("main").is_visible()
    assert page.evaluate("getComputedStyle(document.body).overflowY") == "auto"


def test_login_checks_visible_headings_and_changed_hosts(page):
    page.set_content('<h1>Product</h1><h3>Sign in</h3><input type="password">')
    assert "login_wall" in refs.inspect_capture(page, None, page.url)
    page.locator("h3").evaluate("el => el.hidden = true")
    redirect = SimpleNamespace(url="https://accounts.example.org/", evaluate=page.evaluate)
    assert "login_wall" in refs.inspect_capture(redirect, None, "https://example.org/")
    assert "login_wall" not in refs.inspect_capture(redirect, None, redirect.url)


def test_real_capture_suppresses_consent_and_identifies_blocked_or_empty_pages(tmp_path, monkeypatch):
    for name in ("HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    pages = {
        "good": '<body><div id="cookie" style="position:fixed;inset:0;background:red">'
                '<button onclick="this.parentNode.outerHTML=\'&lt;h1&gt;OK&lt;/h1&gt;\'">Reject all</button></div></body>',
        "login": '<h1>Sign in</h1><input type="password">',
        "bot": "<title>Just a moment...</title>Verify you are human",
        "empty": "<body></body>",
        "blocked": '<div aria-modal="true" style="position:fixed;inset:0">Unavailable page</div>',
    }
    for name, html in pages.items():
        (tmp_path / f"{name}.html").write_text(html, encoding="utf-8")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    urls = [{"url": f"http://127.0.0.1:{server.server_port}/{name}.html", "take": "layout"}
            for name in (*pages, "missing")]
    with serving(server):
        w = worker()
        found = c.referenced(w, [{"references": urls}], tmp_path / "retry")[0]["references"]
        assert w.phase == f"reference:retry {urls[-1]['url']} 375"
    assert "issues" not in found[0] and set(found[0]["shots"]) == set(refs.SIZES)
    # Simply hiding the dialog leaves a blank page. Only the reject click reveals the heading.
    assert all(Path(path).read_bytes().startswith(b"\x89PNG") for path in found[0]["shots"].values())
    for ref, issue in zip(found[1:], ("login_wall", "bot_challenge", "blank_or_empty",
                                     "overlay_blocked", "http_error:404"), strict=True):
        assert issue in ref["issues"]
    assert not found[2]["shots"]


def captured(tmp_path, name):
    path = tmp_path / f"{name}.png"
    path.write_bytes(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUB"
                                      "AScY42YAAAAASUVORK5CYII="))
    return {"url": f"https://example.org/{name}", "take": "grid", "shots": {"1920": str(path)}}


def verdict(key, action, **extra):
    return {"id": key, "verdict": action, "reason": "grid visible", **extra}


def review(*rows):
    return "```ui-reference-review\n" + json.dumps({"reviews": rows}) + "\n```"


@pytest.fixture
def turns(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "checkout", lambda *_: tmp_path)
    turn = Mock()
    monkeypatch.setattr(refactor, "turn", turn)
    return turn


def test_identified_reviews_before_removing_checkout_and_commits_only_kept_pages(tmp_path, monkeypatch, turns):
    w = worker()
    w.repo, w.rid = tmp_path, "run"
    monkeypatch.setattr(ui, "folder_of", lambda *_: tmp_path)
    (tmp_path / "kept.json").write_text("{}", encoding="utf-8")
    pages = [captured(tmp_path, name) for name in ("good", "poor")]
    monkeypatch.setattr(c, "referenced", lambda w, cs, folder: [{**d, "references": [p]} for d, p in zip(cs, pages)])
    order = []
    monkeypatch.setattr(ui, "removed", lambda *_: order.append("removed"))

    def answer(w, run, text, system, path, images, tools, **options):
        order.append(w.phase)
        if w.phase == "identity":
            return concepts(text)
        assert tools == "WebSearch,WebFetch" and images == (tmp_path / "good.png", tmp_path / "poor.png")
        assert "without web lookups" in text and "At most 4 web lookups total across all replacements" in text
        return review(verdict("1.1", "keep"), verdict("2.1", "drop"))

    turns.side_effect = answer
    run = c.identified(w, {"screens": [screen("Home")], "candidates": {"screen": "Home", "depth": "polish"}})
    assert order == ["identity", "identity:review", "removed"]
    assert [d["references"] for d in run["candidates"]["concepts"]] == [[pages[0]], []]


@pytest.mark.parametrize("decision", ["keep", "drop"])
def test_replacements_are_photographed_and_verified_once(tmp_path, turns, decision):
    original, new = (captured(tmp_path, name) for name in ("old", "new"))
    turns.side_effect = [review(verdict("1.1", "replace", replacement=new)), review(verdict("1.1", decision))]
    shoot = Mock(return_value=[{"references": [new]}])
    w = worker()
    result = refs.curate_references(w, {}, [], [{"references": [original]}], tmp_path, "fresh", shoot=shoot)
    shoot.assert_called_once_with(w, [{"references": [{"url": new["url"], "take": "grid"}]}], tmp_path / "retry")
    assert w.phase == "identity:verify" and turns.call_count == 2
    assert turns.call_args.kwargs["tools"] == "" and turns.call_args.args[5] == (tmp_path / "new.png",)
    assert result[0]["references"] == ([new] if decision == "keep" else [])


def test_fatal_diagnostics_override_keep_and_empty_runs_skip_review(tmp_path, turns):
    bad = [{"references": [{"url": "https://example.org", "fault": "timeout"},
                           {**captured(tmp_path, "login"), "issues": ["login_wall"]}]}]
    turns.return_value = review(verdict("1.1", "keep"), verdict("1.2", "keep"))
    w = worker()
    empty = [{"references": []}]
    for cs in (empty, [{"references": [{"shots": {}}]}]):
        assert refs.curate_references(w, {}, [], cs, tmp_path, "", shoot=Mock()) == cs
    turns.assert_not_called()
    assert refs.curate_references(w, {}, [], bad, tmp_path, "", shoot=Mock()) == empty
    assert turns.call_count == 1 and turns.call_args.kwargs["tools"] == "WebSearch,WebFetch"
    assert "At most 4 web lookups total across all replacements" in turns.call_args.args[2]
    w.halt.set()
    with pytest.raises(refactor.Stop, match="cancelled"):
        refs.curate_references(w, {}, [], empty, tmp_path, "", shoot=Mock())


def test_review_maps_context_then_desktops_then_phones_and_discards_failed_retries(tmp_path, turns):
    targets = [{"name": str(n), "shots": captured(tmp_path, str(n))["shots"]} for n in range(6)]
    pages = [captured(tmp_path, name) for name in ("a", "b")]
    pages[0]["shots"]["375"] = captured(tmp_path, "phone")["shots"]["1920"]
    failed = {**captured(tmp_path, "retry"), "issues": ["login_wall"]}
    turns.return_value = review(verdict("1.1", "replace", replacement=pages[1]),
                                verdict("1.2", "replace", replacement=failed))
    shoot = Mock(return_value=[{"references": [failed]}])
    out = refs.curate_references(worker(), {}, targets, [{"references": pages}], tmp_path, "", shoot=shoot)
    assert out == [{"references": []}] and turns.call_count == 1
    assert len(shoot.call_args.args[1][0]["references"]) == 1
    assert [p.stem for p in turns.call_args.args[5]] == ["0", "1", "2", "3", "a", "b", "phone"]
    mapping = json.loads(turns.call_args.args[2].splitlines()[-1])
    assert mapping["references"][0]["images"] == {"1920": 5, "375": 7}


@pytest.mark.parametrize("cap", [0, 1, 2, 3, 4, 5, 6])
def test_small_caps_preserve_the_current_screen_and_empty_inputs_are_safe(cap):
    screens = [screen(0), screen(1)]
    earlier = [candidate(1, screens)]
    item = {"concept": {"references": [{"url": "https://example.org", "shots": shots("ref")}]}}
    images, manifest = refs.allocate_images(screens, item, earlier, cap=cap)
    assert len(images) == cap and bool(manifest["current"]) == bool(cap)
    assert len({p[0] for p in manifest["current"]}) == min(2, cap)
    if cap >= 3:
        assert manifest["refs"]
    if cap >= 4:
        assert manifest["earlier"]
    assert refs.allocate_images([], {}, [{"id": 1, "shots": shots("old")}], cap=cap)[0] == ()


def test_polish_omits_empty_deep_fields_from_prompt_and_output():
    block = directions()
    block["concepts"][0].update(analogy_domain="", interaction_archetype=None, structural_transfer="columns")
    shaped = c.concept_shape(block, ["Home"], depth="polish")["concepts"][0]
    assert "analogy_domain" not in shaped and "interaction_archetype" not in shaped
    assert shaped["structural_transfer"] == "columns"
    prompt = c.concept_text([screen(0)], "polish")
    assert all(key not in prompt for key in c.DEEP_FIELDS)


@pytest.mark.parametrize("host", [
    "127.0.0.1", "localhost", "169.254.169.254", "user:pass@example.com", "10.0.0.1", "172.16.1.1",
    "192.168.1.1", "[::1]", "[::ffff:127.0.0.1]", "[fe80::1]", "[fc00::1]", "0.0.0.0", "224.0.0.1",
    "a.localhost.", "lab.internal", "one.local", "home.arpa", "intranet", "127.1", "0x7f.0.0.1",
    "example.com:99999", "[::", "%31%32%37.0.0.1",
])
def test_model_proposals_and_replacements_require_public_hosts(host):
    page = {"url": f"https://{host}/", "take": "grid"}
    block = directions()
    block["concepts"][0]["references"] = [page]
    with pytest.raises(ValueError, match="url"):
        c.concept_shape(block, ["Home"])
    with pytest.raises(ValueError, match="public"):
        refs._decisions({"reviews": [verdict("1.1", "replace", replacement=page)]}, {"1.1"}, False)


def test_review_requires_one_reasoned_decision_per_id_and_no_second_replacement():
    keep = verdict("1.1", "keep")
    replacement = {"url": "https://example.com", "take": "grid"}
    for rows in ([], [keep, keep], [{**keep, "reason": " "}], [verdict("2.1", "drop")],
                 [verdict("1.1", "replace", replacement={**replacement, "take": "x" * 301})],
                 [verdict("1.1", "replace", replacement={**replacement, "url": "file:///x"})]):
        with pytest.raises(ValueError):
            refs._decisions({"reviews": rows}, {"1.1"}, False)
    with pytest.raises(ValueError):
        refs._decisions({"reviews": [verdict("1.1", "replace", replacement=replacement)]}, {"1.1"}, True)


def test_overlay_warning_allows_visual_keep_and_normalized_duplicates_are_removed(tmp_path, turns):
    first = {**captured(tmp_path, "grid"), "issues": ["overlay_blocked"]}
    same = {**first, "url": "https://EXAMPLE.org/grid/#details"}
    concepts = [{"references": [first, same]}, {"references": [captured(tmp_path, "other")]}]
    turns.return_value = review(verdict("1.1", "keep"), verdict("1.2", "keep"),
                                verdict("2.1", "replace", replacement={**same, "url": "https://Example.org/grid/"}))
    shoot = Mock()
    result = refs.curate_references(worker(), {}, [], concepts, tmp_path, "", shoot=shoot)
    assert result == [{"references": [first]}, {"references": []}]
    assert json.loads(turns.call_args.args[2].splitlines()[-1])["references"][0]["issues"] == ["overlay_blocked"]
    shoot.assert_not_called()


@pytest.mark.parametrize("cancel", [True, False])
def test_retry_preserves_concept_indices_and_stops_before_verification_on_cancel(tmp_path, turns, cancel):
    originals = [{"references": [captured(tmp_path, name)]} for name in ("one", "two")]
    first = {**captured(tmp_path, "bad"), "issues": ["http_error:404"]}
    second = captured(tmp_path, "good")
    turns.side_effect = [review(verdict("1.1", "replace", replacement=first),
                                verdict("2.1", "replace", replacement=second)), review(verdict("2.1", "keep"))]

    def shoot(w, concepts, folder):
        if cancel:
            w.halt.set()
        return [{"references": [first]}, {"references": [second]}]

    if cancel:
        with pytest.raises(refactor.Stop, match="cancelled"):
            refs.curate_references(worker(), {}, [], originals, tmp_path, "", shoot=shoot)
        assert turns.call_count == 1
    else:
        result = refs.curate_references(worker(), {}, [], originals, tmp_path, "", shoot=shoot)
        assert result == [{"references": []}, {"references": [second]}]
        assert turns.call_args.args[5] == (tmp_path / "good.png",)


@pytest.mark.parametrize("direct", [False, True])
def test_large_selection_critique_identity_and_take(tmp_path, monkeypatch, direct):
    from main import ui_critic, ui_refine

    screens = [screen(i) for i in range(17)]
    screens[1]["size"] = [400, 300]
    names = [s["name"] for s in reversed(screens)]
    kept = {n: {"1920": {"elements": [[["id:save"], True]]}} for n in names}
    (tmp_path / "kept.json").write_bytes(json.dumps(kept).encode())
    if direct:
        screens[-1]["primary"] = True
        for s in screens[:-2]:
            s["state_of"] = "15"
    run = {"candidates": {"screens": names, "depth": None if direct else "polish", "direct": direct}}
    w = SimpleNamespace(repo=tmp_path, rid="batch", halt=threading.Event(), note=lambda **kw: {**run, **kw})
    monkeypatch.setattr(ui, "critique_evidence", lambda *_: (screens, kept))
    monkeypatch.setattr(ui, "folder_of", lambda *_: tmp_path)
    monkeypatch.setattr(ui, "removed", Mock())
    monkeypatch.setattr(c, "referenced", lambda w, value, folder: value)
    monkeypatch.setattr(refs, "curate_references", lambda w, run, screens, value, *a, **kw: value)
    turns = []

    def ask(w, run, phase, prompt, tag, shape, images, **kw):
        assert len(images) <= ui.MAX_IMAGES
        if direct:
            assert not kw["tools"] and kw["isolate"]
        turns.append((phase, images))
        if phase == "identity":
            assert ("Distinct issue" if direct else "Unabridged description") in prompt
            assert ("Detailed repair" in prompt) != direct
            assert ("mark_reasons" in prompt) != direct
            assert prompt.count("Save — id:save") == len(screens)
            assert '"marks"' in prompt
            block = refactor.fenced(tag, concepts(prompt))
            return shape({**block, "marks": {str(i+1): "keep" if i else "drop" for i in range(len(names))}})
        if phase == "critique:consistency":
            assert "400" in prompt and "Allowed widths" in prompt and f"`fix` {ui_critic.DETAIL}" in prompt
            finding = dict(screen="1", width=400, tier="reflex", label="Distinct issue",
                           what="Unabridged description", fix="Detailed repair")
            with pytest.raises(ValueError):
                shape({"findings": [dict(finding, screen="0")]})
            return shape({"findings": [finding]})
        batch = list(dict.fromkeys(p.name.split("-")[0] for p in images))
        return shape({"composition": [dict(screen=n, wrong=False, label="l", why="y",
                                           actions=[{"do": "Save", "keys": ["id:save"]}]) for n in reversed(batch)],
                      "findings": []})

    monkeypatch.setattr(ui, "asked", ask)
    run = ui_critic.critiqued(w, run)
    assert [s["composition"]["actions"][0]["id"] for s in c.screens_of(run)] == list(range(1, 18))
    assert run["screens"][1]["findings"][0]["widths"] == [400]
    assert [p for _, images in turns[:2] for p in images] == [
        Path(f"{n}-{width}.png") for n in names for width in (ui.SEEN[:1] if n == "1" else ui.SEEN)]
    assert run["phase"] == "identity" and run["candidates"]["depth"] == "polish"
    result = c.identified(w, run)
    group = result["candidates"]
    primary = tuple(Path(f"{n}-1920.png") for n in names)
    paired = tuple(Path(f"{n}-{width}.png") for n in ["16", "15"] for width in ui.SEEN)
    assert turns[2:] == [("critique:consistency", primary), ("identity", paired if direct else primary)]
    assert [p["screen"] for p in group["purposes"]] == names and len(group["marks"]) == 17
    assert group["marks"]["1"] == ("hide" if direct else "drop")
    if direct:
        assert result["phase"] == "build" and group["progressive"]
        assert len(group["items"]) == 2 and all(not i["concept"]["references"] for i in group["items"])
        return
    assert result["phase"] == "presets"
    other = dict(candidate(2, screens), state="done")
    run["candidates"]["items"] = [other]
    take = ui_refine.take_of(ui_refine.Take(source=2, part="heading"), tmp_path, run, 1, scope="all")
    images, note = ui_refine.revision_images({"take": take, "drawn": ["pin.png"]})
    assert images == (Path("pin.png"), *(Path(f"2-{n}-1920.png") for n in names))
    images, note = ui_refine.revision_images({"take": take}, primary)
    assert len(images) == 24 and images[-1] == Path("2-0-1920.png") and "0 1920px" in note
    assert c.shown(screens, {"preset": "mix"}, [other])[:17] == tuple(reversed(primary))


@pytest.mark.parametrize("count", [17, 24, 35])
def test_revision_overflow_reserves_current_and_source_images(count):
    from main import ui_refine

    current = [Path(f"current-{n}.png") for n in range(17)]
    shots = [Path(f"source-{n}.png") for n in range(count)]
    request = {"take": {"shots": shots}}
    images, _ = ui_refine.revision_images(request, current)
    assert len(images) == ui.MAX_IMAGES and images[0] == current[0] and images[-1] in shots
    if count == 17:
        assert images == tuple(current[:7] + shots)
    images, _ = ui_refine.revision_images(request)
    assert images == tuple(shots[:ui.MAX_IMAGES])
    pins = [Path(f"pin-{n}.png") for n in range(25)]
    images, _ = ui_refine.revision_images({**request, "drawn": pins}, current)
    assert images == tuple(pins[:ui.MAX_IMAGES])
