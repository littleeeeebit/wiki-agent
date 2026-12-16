"""The same diagram nodes must follow changed relationships on desktop and mobile."""

from collections import Counter
from itertools import combinations

import pytest
from playwright.sync_api import expect

pytest_plugins = ["portrait_browser"]


@pytest.mark.parametrize("width,height", [(1920, 1080), (375, 812)])
def test_layout_follows_edges(screen, width, height):
    page, url = screen
    page.set_viewport_size({"width": width, "height": height})
    graphs = {
        "parallel": ("receive --> pack; receive --> inspect; pack --> ship; inspect --> ship", [1, 2, 1]),
        "serial": ("receive --> pack; pack --> inspect; inspect --> ship; ship --> receive", [1, 1, 1, 1]),
    }
    nodes = [
        {"path": name, "diagram": f"graph LR; {edges};", "description": name}
        for name, (edges, _) in graphs.items()
    ]
    page.route("**/api/architecture*", lambda route: route.fulfill(json={
        "revision": "warehouse", "installed": True, "files": len(nodes), "repo": "fixture", "nodes": nodes,
    }))
    page.goto(url)
    if width > 1100:
        page.locator(".rail-switch").get_by_text("기능", exact=True).click()
        page.locator(".destinations summary").click()
    nav = page.locator(".mobile-navigation" if width == 375 else ".destinations")
    nav.get_by_label("앱 구조", exact=True).click()
    for name, (_, ranks) in graphs.items():
        page.get_by_label("구조 보기", exact=True).select_option(name)
        panel = page.get_by_role("group", name=f"{name} 구조 도표", exact=True)
        if width == 375:
            expect(panel.locator("button[data-kind]")).to_have_count(4)
            page.get_by_text("전체 그림 보기", exact=True).click()
        expect(panel.locator("path.flowchart-link")).to_have_count(4)
        cards = panel.locator("g.node[data-kind]")
        expect(cards).to_have_count(4)
        expect(cards.first).to_be_in_viewport()
        boxes = cards.evaluate_all("nodes => nodes.map(n => n.getBoundingClientRect().toJSON())")
        rows = Counter(round(box["top"]) for box in boxes)
        assert [rows[y] for y in sorted(rows)] == ranks
        for a, b in combinations(boxes, 2):
            assert (a["right"] <= b["left"] or b["right"] <= a["left"]
                    or a["bottom"] <= b["top"] or b["bottom"] <= a["top"])
