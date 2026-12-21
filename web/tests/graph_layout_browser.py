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
        {"path": name, "diagram": f"graph LR; {edges};", "description": name, "note": "정비 메모"}
        for name, (edges, _) in graphs.items()
    ]
    nodes.insert(0, dict(path="pipeline", title="실측 파이프라인", description="단계별 결과를 확인합니다.",
                         diagram='graph TD\n  receive["입력 확인"] -->|"원본 데이터"| build["영상 제작"]'))
    translated = []
    page.route("**/api/switch", lambda route: route.fulfill(json={"translate": True, "mode": "full",
                                                                "usage": {"month": "2026-12", "usd": 0, "limit": 10}}))

    def translate(route):
        texts = route.request.post_data_json["texts"]
        translated.extend(texts)
        route.fulfill(json={"texts": texts})

    page.route("**/api/translate", translate)
    page.route("**/api/architecture*", lambda route: route.fulfill(json={
        "revision": "warehouse", "installed": True, "files": len(nodes), "repo": "fixture", "nodes": nodes,
    }))
    page.goto(url)
    if width > 1100:
        page.locator(".rail-switch").get_by_text("기능", exact=True).click()
        page.locator(".destinations summary").click()
    nav = page.locator(".mobile-navigation" if width == 375 else ".destinations")
    nav.get_by_label("앱 구조", exact=True).click()
    native = page.get_by_role("group", name="pipeline 구조 도표", exact=True)
    expect(native).to_contain_text("입력 확인", timeout=15000)
    expect(page.get_by_text("단계별 결과를 확인합니다.")).to_be_visible()
    assert not any("입력 확인" in s or "원본 데이터" in s or "실측 파이프라인" in s or "단계별 결과" in s for s in translated)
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
        page.wait_for_function("""({name, ranks}) => {
            const svg = document.querySelector('[aria-label="' + name + ' 구조 도표"] svg')
            if (!svg?.viewBox.baseVal.width) return false
            const nodes = [...svg.querySelectorAll("g.node[data-kind]")]
            const rows = new Map()
            for (const node of nodes) {
                const rect = node.getBoundingClientRect()
                if (!rect.width || !rect.height) return false
                const y = Math.round(rect.top)
                rows.set(y, (rows.get(y) ?? 0) + 1)
            }
            return [...rows].sort(([a], [b]) => a-b).map(([,n]) => n).join() === ranks.join()
        }""", arg={"name": name, "ranks": ranks})
        boxes = cards.evaluate_all("nodes => nodes.map(n => n.getBoundingClientRect().toJSON())")
        rows = Counter(round(box["top"]) for box in boxes)
        assert [rows[y] for y in sorted(rows)] == ranks
        assert name in translated
        for a, b in combinations(boxes, 2):
            assert (a["right"] <= b["left"] or b["right"] <= a["left"]
                    or a["bottom"] <= b["top"] or b["bottom"] <= a["top"])
