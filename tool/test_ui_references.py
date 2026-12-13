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


def test_overflow_keeps_previous_views_at_a_custom_width(monkeypatch):
    monkeypatch.setattr(ui, "SEEN", (1280,))
    screens = [screen(i) for i in range(3)]
    images, _ = refs.allocate_images(screens, {}, [candidate(1, screens)], cap=3)
    assert images == (Path("0-1280.png"), Path("1-0-1280.png"), Path("1-1-1280.png"))


def test_small_build_retains_order_and_deduplicates_shared_viewports():
    screens = [screen(0)]
    item = {"concept": {"references": [{"url": "https://example.org", "shots": shots("ref")}]}}
    earlier = [candidate(1, screens)]
    assert c.shown(screens, item, earlier) == tuple(Path(p) for s in ("0", "ref", "1-0") for p in shots(s).values())
    assert not refs.attachment_manifest(screens, item, earlier)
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


def test_standalone_svg_without_html_body_needs_visible_width():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()
        page.goto('data:image/svg+xml,<svg xmlns="http://www.w3.org/2000/svg" width="80" height="80"/>')
        assert refs.inspect_capture(page, None, page.url) == []
        page.evaluate("document.documentElement.setAttribute('width', '0')")
        assert refs.inspect_capture(page, None, page.url) == ["blank_or_empty"]
        browser.close()


def test_real_capture_suppresses_consent_and_identifies_blocked_or_empty_pages(tmp_path, monkeypatch):
    for name in ("HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    pages = {
        "good": '<body><div id="cookie" style="position:fixed;inset:0;background:red">'
                '<button onclick="this.parentNode.outerHTML=\'&lt;h1&gt;OK&lt;/h1&gt;\'">Reject all</button></div></body>',
        "login": '<h1>Sign in</h1><input type="password">',
        "bot": "<title>Just a moment...</title>Verify you are human",
        "empty": "<body></body>",
        "blocked": '<div style="position:fixed;inset:0">Unavailable page</div>',
    }
    for name, html in pages.items():
        (tmp_path / f"{name}.html").write_text(html, encoding="utf-8")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    urls = [{"url": f"http://127.0.0.1:{server.server_port}/{name}.html", "take": "layout"}
            for name in (*pages, "missing")]
    with serving(server):
        found = c.referenced(worker(), [{"references": urls}], tmp_path / "refs")[0]["references"]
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

    def answer(w, run, text, system, path, images, tools):
        order.append(w.phase)
        if w.phase == "identity":
            return concepts(text)
        assert tools == c.SEARCH and images == (tmp_path / "good.png", tmp_path / "poor.png")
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
    w.halt.set()
    with pytest.raises(refactor.Stop, match="cancelled"):
        refs.curate_references(w, {}, [], empty, tmp_path, "", shoot=Mock())


def test_review_maps_context_then_desktops_then_phones_and_discards_failed_retries(tmp_path, turns):
    targets = [{"name": str(n), "shots": captured(tmp_path, str(n))["shots"]} for n in range(6)]
    pages = [captured(tmp_path, name) for name in ("a", "b")]
    pages[0]["shots"]["375"] = captured(tmp_path, "phone")["shots"]["1920"]
    failed = {**captured(tmp_path, "retry"), "issues": ["overlay_blocked"]}
    turns.return_value = review(verdict("1.1", "replace", replacement=pages[1]),
                                verdict("1.2", "replace", replacement=failed))
    shoot = Mock(return_value=[{"references": [failed]}])
    out = refs.curate_references(worker(), {}, targets, [{"references": pages}], tmp_path, "", shoot=shoot)
    assert out == [{"references": []}] and turns.call_count == 1
    assert len(shoot.call_args.args[1][0]["references"]) == 1
    assert [p.stem for p in turns.call_args.args[5]] == ["0", "1", "2", "3", "a", "b", "phone"]
    mapping = json.loads(turns.call_args.args[2].splitlines()[-1])
    assert mapping["references"][0]["images"] == {"1920": 5, "375": 7}
