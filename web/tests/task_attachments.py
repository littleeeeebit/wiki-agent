"""Browser fixture for the explicit file and directory controls."""

from pathlib import Path
from tempfile import TemporaryDirectory


def sample(name):
    return {"id": name.split("/")[0], "skipped": 0,
            "items": [{"path": name, "kind": "document", "images": [], "size": 42}]}


def send(page, composer, focus):
    tray = page.get_by_role("region", name="대화", exact=True).locator(".composer")
    send_button = tray.locator("button").first
    assert send_button.inner_text() == "보내" and send_button.is_disabled()
    if focus == "wiki":
        picker = tray.get_by_label("파일 첨부", exact=True)
        picker.set_input_files({"name": "remove.txt", "mimeType": "text/plain", "buffer": b"discard"})
        remove = tray.get_by_role("button", name="첨부 묶음 제거")
        remove.wait_for()
        assert remove.bounding_box()["width"] < 44
        assert send_button.inner_text() == "보내"
        clear = page.locator(".conversation-pane").get_by_role("button", name="문맥 비우기")
        assert clear.evaluate("e => getComputedStyle(e).marginLeft") == "0px"
        with page.expect_response(lambda response: response.request.method == "DELETE" and
                                  response.url.endswith("/attachments/wiki/remove.txt")) as deletion:
            remove.click()
        assert deletion.value.json()["ok"]
        picker.set_input_files(
            {"name": "notes.txt", "mimeType": "text/plain", "buffer": b"notes"})
        tray.get_by_text("notes.txt", exact=False).wait_for()
        with TemporaryDirectory() as temp:
            folder = Path(temp) / "docs"
            folder.mkdir()
            (folder / "a.md").write_bytes(b"example")
            tray.get_by_label("폴더 첨부", exact=True).set_input_files(folder)
            tray.get_by_text("폴더 docs", exact=False).wait_for()
    composer.fill("Synthetic interactive question")
    assert send_button.is_enabled()
    composer.press("Enter")
    page.wait_for_timeout(300)
    if focus == "wiki":
        page.get_by_text("notes.txt", exact=False).first.wait_for()
        assert not tray.get_by_text("notes.txt", exact=False).count()
        page.get_by_text("폴더 docs", exact=False).first.wait_for()


def stage_work(page):
    agent = page.get_by_label("에이전트 세션", exact=True)
    picker = agent.get_by_label("파일 첨부", exact=True)
    picker.set_input_files({"name": "discard.txt", "mimeType": "text/plain", "buffer": b"discard"})
    with page.expect_response(lambda r: r.request.method == "DELETE" and "/work/attachments/discard.txt?" in r.url):
        agent.get_by_role("button", name="첨부 묶음 제거").click()
    picker.set_input_files({"name": "worker.txt", "mimeType": "text/plain", "buffer": b"reference"})
    agent.locator(".composer").get_by_text("worker.txt", exact=False).wait_for()


def check_work(page, request):
    agent = page.get_by_label("에이전트 세션", exact=True)
    assert request["attachments"] == ["worker.txt"]
    agent.get_by_text("worker.txt", exact=False).wait_for()
    assert not agent.locator(".composer").get_by_text("worker.txt", exact=False).count()


async def user_row(request):
    body = await request.json()
    items = [sample("docs/a.md" if name == "docs" else name) for name in body.get("attachments", [])]
    return {"role": "user", "text": body["text"], "attachments": items}
