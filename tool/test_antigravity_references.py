import base64
import os
import subprocess

import pytest

from agent import antigravity, antigravity_commands, antigravity_edits, read_tools
from agent.chat_session import ChatSession
from main import ui_adopt, ui_improve


@pytest.fixture
def reference(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    adopted = runs / "project" / "run-1" / "adopted"
    adopted.mkdir(parents=True)
    monkeypatch.setattr(ui_improve, "RUNS", runs)
    return adopted


def test_adopted_dir_requires_valid_ui_metadata_and_no_links(reference, tmp_path):
    spec = {"repo": "project", "source": {"focus": "ui", "run": "run-1"}}
    assert ui_adopt.adopted_dir(spec) == reference.resolve()
    for repo, source in [("../project", spec["source"]), ("project", {"focus": "ui", "run": "../run-1"}),
                         ("project", {"focus": "other", "run": "run-1"}), ("project", {"focus": "ui", "run": "missing"})]:
        assert ui_adopt.adopted_dir({"repo": repo, "source": source}) is None
    alias = reference.parent.parent / "linked"
    try:
        alias.symlink_to(reference.parent, target_is_directory=True)
    except OSError:
        return
    assert ui_adopt.adopted_dir({"repo": "project", "source": {"focus": "ui", "run": "linked"}}) is None


def test_reference_text_and_image_are_bounded_and_cannot_escape(reference, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    html = reference / "page.html"
    html.write_text("approved marker", encoding="utf-8")
    png = reference / "screen.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
    opts = {"read_roots": (reference.resolve(),)}
    assert "approved marker" in read_tools.call(repo, "repo_read", {"path": str(html)}, **opts)
    mime, data = read_tools.image(repo, {"path": str(png)}, **opts)
    assert mime == "image/png" and data == png.read_bytes()
    outside = tmp_path / "outside.png"
    outside.write_bytes(png.read_bytes())
    with pytest.raises(ValueError):
        read_tools.call(repo, "repo_read", {"path": str(reference / ".." / "adopted" / "page.html")}, **opts)
    with pytest.raises(ValueError):
        read_tools.image(repo, {"path": str(outside)}, **opts)
    with pytest.raises(ValueError):
        read_tools.call(repo, "repo_read", {"path": str(outside)}, workspace=True, **opts)
    png.write_bytes(b"not png")
    with pytest.raises(ValueError):
        read_tools.image(repo, {"path": str(png)}, **opts)
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 5_000_000)
    with pytest.raises(ValueError):
        read_tools.image(repo, {"path": str(png)}, **opts)
    hard = reference / "hard.html"
    os.link(html, hard)
    with pytest.raises(ValueError):
        read_tools.call(repo, "repo_read", {"path": str(hard)}, **opts)
    try:
        link = reference / "link.html"
        link.symlink_to(html)
    except OSError:
        return
    with pytest.raises(ValueError):
        read_tools.call(repo, "repo_read", {"path": str(link)}, **opts)
    try:
        image_link = reference / "link.png"
        image_link.symlink_to(outside)
    except OSError:
        return
    with pytest.raises(ValueError):
        read_tools.image(repo, {"path": str(image_link)}, **opts)


def test_image_mcp_result_is_image_with_compact_summary(reference, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    png = reference / "screen.png"
    content = b"\x89PNG\r\n\x1a\nfixture"
    png.write_bytes(content)
    data = {"repo": str(repo), "tools": ["Read"], "server": "fixture", "write": False,
            "evidence": {}, "verification": None, "read_roots": [str(reference)]}
    result = antigravity.read_response({"id": 1, "method": "tools/call", "params": {
        "name": "repo_read_image", "arguments": {"path": str(png)}}}, data)["result"]
    assert result["content"][0]["text"] == f"Image: screen.png (image/png, {len(content)} bytes)"
    assert base64.b64decode(result["content"][1]["data"]) == content
    assert result["content"][1]["mimeType"] == "image/png"


def test_reference_is_not_a_write_or_command_scope(reference, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    file = reference / "page.html"
    file.write_text("original", encoding="utf-8")
    data = {"repo": str(repo), "tools": ["Write", "Edit", "Bash"], "write": True,
            "verification": None, "read_roots": [str(reference)]}
    for name, args in (("repo_write", {"file_path": str(file), "content": "changed"}),
                       ("repo_edit", {"file_path": str(file), "old_string": "original", "new_string": "changed"})):
        with pytest.raises(ValueError):
            antigravity_edits.Change(data, name, args)
    with pytest.raises(ValueError):
        antigravity_commands._resolve_cwd(data, str(reference))
    assert file.read_text(encoding="utf-8") == "original"


def test_reference_roots_cannot_overlap_writable_checkout(tmp_path):
    repo = tmp_path / "repo"
    nested = repo / "adopted"
    nested.mkdir(parents=True)
    with pytest.raises(ValueError):
        ChatSession(repo, read_roots=(nested,))


def test_image_execution_records_only_the_text_summary(reference, tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    png = reference / "screen.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\nfixture")
    results = []
    with antigravity.Policy(repo, "Read", False, None, read_roots=(reference,), results=results) as policy:
        monkeypatch.setattr(policy, "_grant", lambda *args: policy.data)
        class Process:
            def alive(self):
                return True
            def close(self):
                pass
        policy._process = Process()
        response = policy.execute({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "repo_read_image", "arguments": {"path": str(png)}}}, ("127.0.0.1", 1), 2)
        assert response["result"]["content"][1]["type"] == "image"
        assert results == ["Image: screen.png (image/png, 15 bytes)"]
        policy._process = None


def test_work_and_review_sessions_replace_cached_reference_roots(reference, tmp_path, monkeypatch):
    from main import loop, oneshot_needs, release_repair, specs, work

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    spec = {"repo": "project", "id": "task", "source": {"focus": "ui", "run": "run-1"},
            "pr": {"number": 12, "head": "abc"}, "cell": {"model": "agy:fixture", "effort": "", "fast": False}}
    monkeypatch.setattr(specs, "owner", lambda path: spec)
    monkeypatch.setattr(specs, "system", lambda path: "system")
    monkeypatch.setattr(oneshot_needs, "agent", lambda spec: ({}, False))
    monkeypatch.setattr(oneshot_needs, "rotated", lambda *args: None)
    monkeypatch.setattr(release_repair, "unshared", lambda spec: {})
    monkeypatch.setattr(work, "settings", lambda: {"bypass": False})
    monkeypatch.setattr(work, "recall", lambda *args: [])
    monkeypatch.setattr(work, "started_from", lambda *args: "")
    monkeypatch.setattr(work, "resumable", lambda *args: None)
    monkeypatch.setattr(loop, "settings", lambda: {"review_models": {}, "review_effort": ""})
    monkeypatch.setattr(loop, "review_model", lambda *args: "agy:fixture")
    monkeypatch.setattr(loop.verification, "cloud", lambda spec: False)
    monkeypatch.setattr(loop, "folder", lambda *args: tmp_path / "review")
    first = work.session(repo, "agy:fixture", "")
    review = loop.cell(spec, repo)
    assert first.read_roots == review.read_roots == (reference.resolve(),)
    assert work.session(repo, "agy:fixture", "") is first
    assert loop.cell(spec, repo) is review
    spec["source"] = {"focus": "other"}
    try:
        assert work.session(repo, "agy:fixture", "") is not first
        assert loop.cell(spec, repo) is not review
    finally:
        work._sessions.pop(str(repo)).close()
        loop.close_cell("project", 12)
