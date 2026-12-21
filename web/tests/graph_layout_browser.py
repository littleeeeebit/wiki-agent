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
        "join": ('receive -->|"원본 데이터"| pack; receive -->|"검사 대상"| inspect; '
                     'pack -->|"포장 결과"| ship; inspect -->|"검사 결과"| ship', [1, 2, 1]),
        "pair": ('receive -->|"입력 데이터"| ship', [2]),
        "four": ("receive --> pack; pack --> inspect; inspect --> ship", [2, 2]),
        "short": ('receive -->|"원본 데이터"| pack; pack -->|"검사 결과"| ship', [3]),
        "wrapped": ('receive -->|"원본 영상"| split; split -->|"분리된 배경음 스템"| translate; '
                    'translate -->|"화자에 맞게 번역한 한국어 대사"| synth; synth -->|"합성 음성"| mix; '
                    'mix -->|"최종 영상"| ship', [3, 3]),
        "crossing": ('aa -->|"공유 입력 자료"| cc; aa -->|"첫 번째 교차 자료"| dd; '
                     'bb -->|"두 번째 교차 자료"| cc; bb -->|"공유 출력 자료"| dd', [2, 2]),
        "returns": ('aa --> bb; bb --> cc; cc --> dd; dd --> ee; aa -->|"첫 번째 자료"| cc; '
                    'aa -->|"두 번째 자료"| dd; aa -->|"세 번째 자료"| ee; bb -->|"검토 자료"| dd; '
                    'ee --> ff; ff --> gg; gg -->|"재검사 자료"| ff; gg -->|"반환 자료"| aa', [1] * 7),
        "video": ('setup -->|"준비된 시청 요청"| receive; receive -->|"영상 전체 오디오"| stems; '
                  'stems -->|"선택된 대사 스템"| speakers; speakers -->|"화자별 분리 발화"| text; '
                  'text -->|"번역 대사와 참조 음성"| voice; voice -->|"검사된 한국어 음성"| mix; '
                  'mix -->|"렌더된 영상 구간"| delivery; delivery -->|"처리 결과"| final-verify; '
                  'speakers -->|"화자 참조 음성"| voice; stems -->|"선택된 배경음 스템"| mix; '
                  'text -->|"발화와 비언어 소리"| mix', [3, 3, 3]),
        "packaged_food": ('reference -->|"보정된 기준 이미지"| plan; plan -->|"영문 광고 기획"| translation; '
                          'plan -->|"기준 이미지와 컷 기획"| keyframes; keyframes -->|"컷별 기준 장면"| motion; '
                          'motion -->|"컷 영상과 편집 기획"| compose; plan -->|"편집 기획"| compose; '
                          'compose -->|"완성 영상"| inspection; translation -->|"한글 기획"| inspection; '
                          'inspection -->|"처리 결과"| final-verify', [1, 1, 2, 1, 1, 1, 1]),
        "feedback": ('receive --> pack; pack --> inspect; inspect --> ship; '
                   'ship -->|"검사 후 다시 전달하는 원본 데이터"| receive', [1, 1, 1, 1]),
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
    for name, (edges, ranks) in graphs.items():
        page.get_by_label("구조 보기", exact=True).select_option(name)
        panel = page.get_by_role("group", name=f"{name} 구조 도표", exact=True)
        if width == 375:
            expect(panel.locator("button[data-kind]")).to_have_count(sum(ranks))
            page.get_by_text("전체 그림 보기", exact=True).click()
        expect(panel.locator("path.flowchart-link")).to_have_count(edges.count("-->"))
        cards = panel.locator("g.node[data-kind]")
        expect(cards).to_have_count(sum(ranks))
        expect(cards.first).to_be_in_viewport()
        # A translation refresh can remount the SVG. Read all geometry in the same frame.
        boxes, labels, bounds = page.wait_for_function("""({name, count}) => {
            const svg = document.querySelector('[aria-label="' + name + ' 구조 도표"] svg')
            if (!svg?.viewBox.baseVal.width) return false
            const rects = selector => Array.from(svg.querySelectorAll(selector), e => ({
                ...e.getBoundingClientRect().toJSON(), id: e.dataset.node
            })).filter(r => r.width && r.height)
            const boxes = rects("g.node[data-kind]")
            if (boxes.length !== count) return false
            const v = svg.viewBox.baseVal, m = svg.getScreenCTM()
            const bounds = [new DOMPoint(v.x,v.y), new DOMPoint(v.x+v.width,v.y+v.height)]
                .map(p => p.matrixTransform(m)).map(p => [p.x,p.y])
            return [boxes, rects("g.edgeLabel rect.background"), bounds]
        }""", arg={"name": name, "count": sum(ranks)}).json_value()
        rows = Counter(round(box["top"]) for box in boxes)
        assert [rows[y] for y in sorted(rows)] == ranks, (name, boxes)
        if name in ("serial", "parallel"):
            assert name in translated
        assert len(labels) == edges.count('-->|')
        for label in [*boxes, *labels]:
            assert bounds[0][0] <= label["left"] < label["right"] <= bounds[1][0]
            assert bounds[0][1] <= label["top"] < label["bottom"] <= bounds[1][1]
        for a, b in combinations([*boxes, *labels], 2):
            assert (a["right"] <= b["left"] or b["right"] <= a["left"]
                    or a["bottom"] <= b["top"] or b["bottom"] <= a["top"]), (name, a, b)
        counts = {"video": 3, "packaged_food": 2, "feedback": 1, "returns": 6}
        if name in counts:
            detours = panel.locator("path[data-route]")
            expect(detours).to_have_count(counts[name])
            assert detours.evaluate_all("""paths => paths.every(path => {
                const svg = path.ownerSVGElement, v = svg.viewBox.baseVal, m = path.getScreenCTM()
                const cards = [...svg.querySelectorAll('g.node > rect')].map(e => e.getBoundingClientRect())
                const length = path.getTotalLength()
                for (let d = 1; d < length; d += 2) {
                    const p = path.getPointAtLength(d), {x, y} = p.matrixTransform(m)
                    if (p.x < v.x || p.x > v.x+v.width || p.y < v.y || p.y > v.y+v.height) return false
                    if (cards.some(c => x > c.left && x < c.right && y > c.top && y < c.bottom)) return false
                }
                return path.hasAttribute('marker-end')
            })"""), name
        if name == "returns":
            assert detours.evaluate_all("""paths => {
                const starts = paths.filter(p => p.dataset.from === "aa")
                    .map(p => p.getPointAtLength(0).x)
                const left = paths.filter(p => p.getBBox().x < 0)
                return new Set(starts).size === 3 && left.length === 3
            }""")
        if name == "video" and width == 1920:
            panel.locator("g[data-node=mix]").hover()
            expect(panel.locator("path.connected")).to_have_count(4)
            expect(panel.locator("g.edgeLabel.connected")).to_have_count(4)
            expect(panel.locator("path[data-from=setup]")).to_have_css("opacity", "0.25")
            expect(panel.locator("path[data-from=stems][data-to=mix]")).to_have_css("stroke-width", "3.6px")
            page.mouse.move(0, 0)
            expect(panel.locator("path[data-from=setup]")).to_have_css("opacity", "1")
            expect(panel.locator("path.connected")).to_have_count(0)
        if name in ("short", "wrapped"):
            positions = {box["id"]: box["left"] for box in boxes}
            xs = [positions[node] for node in (["receive", "pack", "ship"] if name == "short" else
                                               ["receive", "split", "translate", "synth", "mix", "ship"])]
            assert xs[0] < xs[1] < xs[2]
            if name == "wrapped":
                assert xs[2] == pytest.approx(xs[3]) and xs[3] > xs[4] > xs[5]
