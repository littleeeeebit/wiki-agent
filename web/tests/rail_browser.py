"""Rail controls follow the current pane and update state across window sizes."""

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
    for width, owner in [(375, ".mobile-header"), (1200, ".rail-brand")]:
        page.set_viewport_size({"width": width, "height": 812})
        for label in ("설정", "새 창"):
            expect(page.locator(owner).get_by_role("button", name=label, exact=True)).to_be_visible()
            assert page.get_by_role("button", name=label, exact=True).count() == 1


@pytest.mark.parametrize("width", [360, 390, 768, 1024, 1101, 1280, 1440, 1920, 2560])
def test_update_clears_composer(screen, width):
    page, url = screen
    page.set_viewport_size({"width": width, "height": 812})
    page.route("**/api/update*", lambda route: route.fulfill(json={
        "state": "available", "remote": "abc123", "running": "abc122", "behind": 3,
    }))
    page.route("**/api/providers/usage", lambda route: route.fulfill(json={
        "providers": [{"provider": "codex", "quota": []}],
    }))
    page.goto(url)
    offer = page.locator(".update-offer")
    expect(offer).to_be_visible()
    expect(offer.locator("summary")).to_contain_text("3개 커밋 업데이트 가능")
    for height in [812, 430, 680]:
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate("document.documentElement.style.fontSize='125%'")
        page.wait_for_function("""() => {
            const panel = document.querySelector('.update-offer').getBoundingClientRect()
            const frame = document.querySelector('.conversation-pane .composer-frame')?.getBoundingClientRect()
            return frame?.width && panel.bottom <= frame.top && panel.top >= 0 && panel.right <= innerWidth &&
                frame.bottom <= innerHeight && document.documentElement.scrollWidth <= innerWidth
        }""", timeout=3000)
    page.keyboard.press("Escape")
    expect(offer).to_have_count(0)
    page.get_by_role("button", name="업데이트 확인", exact=True).click()
    expect(offer).to_be_visible()
    offer.get_by_role("button", name="업데이트 닫기").click()
    page.reload()
    if width <= 1100:
        page.get_by_role("navigation", name="화면").get_by_role("button", name="작업 목록").click()
    rail = page.locator(".task-rail")
    expect(rail.get_by_role("button", name="작업 목록 접기")).to_have_count(0)
    summary = rail.locator(".provider-limits summary")
    summary.click()
    expect(summary.locator("+ div")).to_be_visible()
    expect(offer).to_have_count(0)


@pytest.mark.parametrize("status,action", [
    ({"stale": True}, "다시 확인"),
    ({"state": "current", "backend_changed": True}, "다시 시작"),
    ({"packaged": True}, "업데이트 확인"),
])
def test_update_actions_fit(screen, status, action):
    page, url = screen
    page.set_viewport_size({"width": 1440, "height": 900})
    page.add_init_script(STUB)
    page.route("**/api/update*", lambda route: route.fulfill(json=status))
    page.goto(url)
    owner = ".rail-brand" if status.get("packaged") else ".update-offer"
    button = page.locator(owner).get_by_role("button", name=action, exact=True)
    expect(button).to_be_visible()
    assert button.evaluate("""b => {
      const bounds = document.documentElement.getBoundingClientRect(), rect = b.getBoundingClientRect()
      return rect.left >= bounds.left && rect.right <= bounds.right && b.scrollWidth <= b.clientWidth
    }""")
