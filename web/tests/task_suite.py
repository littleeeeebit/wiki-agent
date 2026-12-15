"""Check navigation from an execution record to its reviewed source."""

from playwright.sync_api import expect


def check_review_preview(page, suite, review_header):
    answer = suite.locator(".prose-answer").filter(has_text=review_header)
    answer.get_by_role("button", name="ui/Answer.svelte:29", exact=True).click()
    assert not answer.locator("pre button").count()
    assert not answer.locator(".language-finding-meta").is_visible()
    drawer = page.locator(".file-peek").filter(has_text="Reviewed source line")
    drawer.get_by_text("리뷰 커밋 abcdef0").wait_for()
    for tab in ("에이전트", "리뷰"):
        page.get_by_role("tab", name=tab, exact=True).click()
        expect(suite).to_be_visible()
        expect(drawer).to_be_visible()
    drawer.get_by_role("button", name="닫기").click()
    for file in ("ui/a%23b.svelte", "ui/a#b.svelte"):
        answer.get_by_role("button", name=file + ":2", exact=True).click()
        pane = page.locator(".file-peek")
        expect(pane.locator("pre")).to_contain_text(file)
        pane.get_by_role("button", name="닫기").click()
