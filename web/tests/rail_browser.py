"""Rail controls follow the current pane and fold state across window sizes."""

import pytest
from playwright.sync_api import expect

from screen_state_browser import STUB

pytest_plugins = ["portrait_browser"]


@pytest.mark.parametrize("maintenance", [False, True])
def test_window_controls_have_one_owner(screen, maintenance):
    page, url = screen
    page.add_init_script(STUB)
    page.route("**/api/verify/main", lambda route: route.fulfill(json={"maintenance": maintenance}))
    page.goto(url)
    if not maintenance:
        page.get_by_role("navigation", name="화면").get_by_role("button", name="작업 목록").click()
    rail = page.locator(".task-rail")
    expect(rail).to_be_visible()
    for width, owner in [(375, ".mobile-header"), (1200, ".rail-footer")]:
        page.set_viewport_size({"width": width, "height": 812})
        for label in ("설정", "새 창"):
            expect(page.locator(owner).get_by_role("button", name=label, exact=True)).to_be_visible()
            assert page.get_by_role("button", name=label, exact=True).count() == 1


@pytest.mark.parametrize("width", [375, 1101, 1200, 1279, 1280, 1920])
def test_rail_disclosures_follow_fold_state(screen, width):
    page, url = screen
    page.set_viewport_size({"width": width, "height": 812})
    page.route("**/api/update*", lambda route: route.fulfill(json={
        "state": "available", "remote": "abc123", "running": "abc122", "behind": 3,
    }))
    page.route("**/api/providers/usage", lambda route: route.fulfill(json={
        "providers": [{"provider": "codex", "quota": []}],
    }))
    page.goto(url)
    if width == 375:
        page.get_by_role("navigation", name="화면").get_by_role("button", name="작업 목록").click()
    rail = page.locator(".task-rail")
    for folded in ([False] if width == 375 else [False, True, False]):
        if folded:
            rail.get_by_role("button", name="작업 목록 접기").click()
        for card, label, short in [(".provider-limits", "CLI 사용 한도", "한도"),
                                   ('[aria-label="업데이트"]', "3개 커밋 업데이트 가능", "업데이트")]:
            summary = rail.locator(card).locator("summary")
            summary.wait_for()
            assert summary.inner_text().strip() == (short if folded else label)
            if not summary.evaluate("s => s.parentElement.open"):
                summary.click()
            content = summary.locator("+ div")
            expect(content).to_be_visible()
            assert content.evaluate("""(el, folded) => {
              const rail = el.closest('aside').getBoundingClientRect(), box = el.getBoundingClientRect()
              return folded ? box.left >= rail.right && box.width >= 200 && box.right <= innerWidth
                            : box.left >= rail.left && box.right <= rail.right
            }""", folded)
            summary.click()
        if folded:
            rail.get_by_role("button", name="작업 목록 펼치기").click()


@pytest.mark.parametrize("status,action", [
    ({"stale": True}, "다시 확인"),
    ({"state": "current", "backend_changed": True}, "다시 시작"),
    ({"packaged": True}, "업데이트 확인"),
])
def test_folded_update_actions_fit(screen, status, action):
    page, url = screen
    page.set_viewport_size({"width": 1440, "height": 900})
    page.add_init_script(STUB)
    page.route("**/api/update*", lambda route: route.fulfill(json=status))
    page.goto(url)
    rail = page.locator(".task-rail")
    rail.get_by_role("button", name="작업 목록 접기").click()
    button = rail.get_by_role("button", name=action, exact=True)
    expect(button).to_be_visible()
    assert button.evaluate("""b => {
      const bounds = b.closest('aside').getBoundingClientRect(), rect = b.getBoundingClientRect()
      return rect.left >= bounds.left && rect.right <= bounds.right && b.scrollWidth <= b.clientWidth
    }""")
