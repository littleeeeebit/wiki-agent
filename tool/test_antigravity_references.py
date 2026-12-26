import base64
import os
from pathlib import Path
import subprocess

import pytest

from agent import antigravity, antigravity_commands, antigravity_edits, read_tools
from agent.chat_session import ChatSession
from main import chat_attachments, ui_adopt, ui_improve


@pytest.fixture
def reference(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_attachments.app_paths, "RAW", tmp_path / "raw")
    runs = chat_attachments.ui_runs()
    adopted = runs / "project" / "run-1" / "adopted"
    adopted.mkdir(parents=True)
    monkeypatch.setattr(ui_improve, "RUNS", runs)
    return adopted


def test_adopted_dir_requires_valid_ui_metadata_and_no_links(reference):
    spec = {"repo": "project", "source": {"focus": "ui", "run": "run-1"}}
    assert ui_adopt.adopted_dir(spec) == reference.resolve()
    for repo, source in [("../project", spec["source"]), (".", spec["source"]),
                         ("project", {"focus": "ui", "run": "../run-1"}),
                         ("project", {"focus": "ui", "run": "."}),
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
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * (2_500_000 - 8))
    assert read_tools.image(repo, {"path": str(png)}, **opts)[0] == "image/png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 2_500_000)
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
    from agent import antigravity_workspace as workspace
    from agent.antigravity_windows import Windows

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    verify = tmp_path / "verify"
    verify.mkdir()
    nested = repo / "raw" / "ui" / "runs" / "wiki-agent" / "run-1" / "adopted"
    nested.mkdir(parents=True)
    (repo / ".gitignore").write_text("raw/ui/runs/\n", encoding="utf-8")
    (nested / "page.html").write_text("adopted html", encoding="utf-8")
    (nested / "screen.png").write_bytes(b"\x89PNG\r\n\x1a\nfixture")
    # 1. Equal, enclosing, or overlapping verification must still be rejected.
    for bad in (repo, tmp_path):
        with pytest.raises(ValueError):
            ChatSession(repo, read_roots=(bad,))
    with pytest.raises(ValueError):
        ChatSession(repo, verification=verify, read_roots=(verify,))
    # 2. Nested read_root inside repo (including gitignored self-repo runs) is allowed for reads,
    #    but blocked from writes, edits, command cwd, and coding publication.
    chat = ChatSession(repo, write=True, read_roots=(nested,))
    try:
        assert chat.read_roots == (nested.resolve(),)
    finally:
        chat.close()
    assert "adopted html" in read_tools.call(repo, "repo_read", {"path": str(nested / "page.html")},
                                             workspace=True, read_roots=(nested,))
    assert read_tools.image(repo, {"path": str(nested / "screen.png")},
                            workspace=True, read_roots=(nested,))[0] == "image/png"
    data = {"repo": str(repo), "tools": ["Write", "Edit", "Bash"], "write": True,
            "verification": None, "read_roots": [str(nested)]}
    for name, args in (("repo_write", {"file_path": str(nested / "new.html"), "content": "changed"}),
                       ("repo_edit", {"file_path": str(nested / "page.html"),
                                      "old_string": "adopted", "new_string": "changed"})):
        with pytest.raises(ValueError):
            antigravity_edits.Change(data, name, args)
    with pytest.raises(ValueError):
        antigravity_commands._resolve_cwd(data, str(nested))
    if os.name == "nt":
        # Non-ignored nested read_root must still be excluded from inventory and refused on publish.
        unignored = repo / "unignored_adopted"
        unignored.mkdir()
        (unignored / "keep.txt").write_text("original", encoding="utf-8")
        win = Windows()
        shadow = tmp_path / "shadow"
        shadow.mkdir()
        rel_unignored = unignored.relative_to(repo)
        before = workspace.inventory(win, repo, destination=shadow, permit=lambda: None,
                                     exclude_roots=(rel_unignored,))
        assert not (shadow / "unignored_adopted").exists()
        (shadow / "unignored_adopted").mkdir()
        (shadow / "unignored_adopted" / "keep.txt").write_text("tampered", encoding="utf-8")
        with pytest.raises(ValueError):
            workspace.inventory(win, shadow, output=True, permit=lambda: None, exclude_roots=(rel_unignored,))
        with pytest.raises(ValueError):
            workspace.publish(win, repo, shadow, before, {**before, rel_unignored / "keep.txt": b"x"},
                              lambda a=None: a() if a else None, exclude_roots=(rel_unignored,))
        assert (unignored / "keep.txt").read_text(encoding="utf-8") == "original"
        # End-to-end coding command cannot modify or create files inside nested read_root.
        def permit(action=None):
            if action:
                action()
        cmd_data = {"write": True, "repo": str(repo), "read_roots": [str(unignored)]}
        with pytest.raises(ValueError):
            antigravity_commands.run(cmd_data, "New-Item -ItemType Directory -Force unignored_adopted | Out-Null; "
                                     "Set-Content unignored_adopted/hack.txt 'bad'",
                                     repo, 30, extra_env=None, permit=permit)
        assert not (unignored / "hack.txt").exists()


def test_readonly_image_enforces_tracked_or_pinned_evidence_and_allows_read_roots(reference, tmp_path):
    import hashlib

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    tracked = repo / "tracked.png"
    tracked_bytes = b"\x89PNG\r\n\x1a\ntracked"
    tracked.write_bytes(tracked_bytes)
    subprocess.run(["git", "-C", str(repo), "add", "tracked.png"], check=True)
    (repo / ".gitignore").write_text("ignored/\n", encoding="utf-8")
    (repo / "ignored").mkdir()
    secret = repo / "ignored" / "secret.png"
    secret.write_bytes(b"\x89PNG\r\n\x1a\nsecret")
    (repo / "untracked.png").write_bytes(b"\x89PNG\r\n\x1a\nuntracked")
    local_dir = repo / "local"
    local_dir.mkdir()
    evidence_png = local_dir / "shot.png"
    evidence_bytes = b"\x89PNG\r\n\x1a\nevidence"
    evidence_png.write_bytes(evidence_bytes)
    ref_png = reference / "adopted.png"
    ref_bytes = b"\x89PNG\r\n\x1a\nadopted"
    ref_png.write_bytes(ref_bytes)
    evidence = {"local/shot.png": hashlib.sha256(evidence_bytes).hexdigest()}
    data = {"repo": str(repo), "tools": ["Read"], "server": "fixture", "write": False,
            "evidence": evidence, "verification": None, "read_roots": [str(reference)]}

    for denied in ("ignored/secret.png", "untracked.png"):
        with pytest.raises(ValueError):
            read_tools.image(repo, {"path": denied}, evidence, workspace=False, read_roots=(reference,))
        resp = antigravity.read_response({"id": 1, "method": "tools/call", "params": {
            "name": "repo_read_image", "arguments": {"path": denied}}}, data)
        assert "error" in resp

    for allowed, expected in (("tracked.png", tracked_bytes), ("local/shot.png", evidence_bytes),
                              (str(ref_png), ref_bytes)):
        resp = antigravity.read_response({"id": 2, "method": "tools/call", "params": {
            "name": "repo_read_image", "arguments": {"path": allowed}}}, data)
        assert base64.b64decode(resp["result"]["content"][1]["data"]) == expected

    evidence_png.write_bytes(b"\x89PNG\r\n\x1a\ntampered")
    with pytest.raises(ValueError):
        read_tools.image(repo, {"path": "local/shot.png"}, evidence, workspace=False, read_roots=(reference,))


def test_unresolved_relative_repo_and_read_roots(tmp_path, monkeypatch):
    (tmp_path / "sub").mkdir()
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    tracked_txt = repo / "note.txt"
    tracked_txt.write_text("hello", encoding="utf-8")
    tracked_png = repo / "note.png"
    tracked_png.write_bytes(b"\x89PNG\r\n\x1a\nnote")
    subprocess.run(["git", "-C", str(repo), "add", "note.txt", "note.png"], check=True)
    adopted = tmp_path / "runs" / "adopted"
    adopted.mkdir(parents=True)
    (adopted / "page.html").write_text("ref html", encoding="utf-8")
    (adopted / "screen.png").write_bytes(b"\x89PNG\r\n\x1a\nref")

    monkeypatch.chdir(tmp_path)
    rel_repo = Path("sub/../repo")
    rel_root = Path("sub/../runs/adopted")
    assert "1: hello" in read_tools.call(rel_repo, "repo_read", {"path": "note.txt"}, read_roots=(rel_root,))
    assert "1: ref html" in read_tools.call(rel_repo, "repo_read", {"path": str(adopted / "page.html")},
                                            read_roots=(rel_root,))
    assert read_tools.image(rel_repo, {"path": "note.png"}, read_roots=(rel_root,))[0] == "image/png"
    assert read_tools.image(rel_repo, {"path": str(adopted / "screen.png")}, read_roots=(rel_root,))[0] == "image/png"


def test_repo_read_binary_file_returns_clear_hint_without_leaking_other_errors(reference, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    tracked_png = repo / "tracked.png"
    tracked_png.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    subprocess.run(["git", "-C", str(repo), "add", "tracked.png"], check=True)
    ref_png = reference / "screen.png"
    ref_png.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    data = {"repo": str(repo), "tools": ["Read"], "server": "fixture", "write": False,
            "evidence": {}, "verification": None, "read_roots": [str(reference)]}

    spec = next(s for s in read_tools.SPECS if s["name"] == "repo_read")
    assert "binary/image" in spec["description"] and "reference folders" in spec["description"]

    for target in ("tracked.png", str(ref_png)):
        err = antigravity.read_response({"id": 1, "method": "tools/call", "params": {
            "name": "repo_read", "arguments": {"path": target}}}, data)["error"]
        assert err["message"] == "바이너리 파일은 repo_read로 읽을 수 없다 — 이미지는 repo_read_image를 사용하라"

    other = antigravity.read_response({"id": 2, "method": "tools/call", "params": {
        "name": "repo_read", "arguments": {"path": "missing.txt"}}}, data)["error"]
    assert other["message"] == "파일을 찾을 수 없다."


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
        policy.pending_images = []
        queued = policy.execute({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "repo_read_image", "arguments": {"path": str(png)}}}, ("127.0.0.1", 1), 2)
        assert len(queued["result"]["content"]) == 1
        assert policy.pending_images == [(str(png), response["result"]["content"][1])]
        policy._process = None


def test_work_and_review_sessions_replace_cached_reference_roots(reference, tmp_path, monkeypatch):
    from main import channels, loop, oneshot_needs, release_repair, specs, work
    original = tmp_path / "project"
    monkeypatch.setattr(channels, "repo_for", lambda name: original if name == original.name else None)

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    spec = {"repo": "project", "id": "task", "source": {"focus": "ui", "run": "run-1"},
            "pr": {"number": 12, "head": "abc"}, "cell": {"model": "agy:fixture", "effort": "", "fast": False}}
    monkeypatch.setattr(specs, "owner", lambda path: spec)
    monkeypatch.setattr(specs, "system", lambda path: "system")
    monkeypatch.setattr(oneshot_needs, "agent", lambda spec, path=None: ({}, False))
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
    sent = chat_attachments.work_sent_dir(Path(spec["repo"]), repo)
    assert first.read_roots == review.read_roots == (reference.resolve(),)
    assert work.session(repo, "agy:fixture", "") is first
    assert loop.cell(spec, repo) is review
    snapshot = tmp_path / "attachments"
    snapshot.mkdir()
    monkeypatch.setattr(specs, "attachment_dir", lambda _: snapshot)
    (sent / ("a" * 32)).mkdir(parents=True)
    assert work.session(repo, "agy:fixture", "").read_roots == (reference.resolve(), snapshot, sent)
    reviewer = loop.cell(spec, repo)
    assert reviewer.read_roots == (reference.resolve(), snapshot, sent)
    assert str(sent) in reviewer.system
    spec["source"] = {"focus": "other"}
    try:
        subprocess.run(["git", "init", "-q", str(original)], check=True)
        worker = work.session(repo, "agy:fixture", "")
        assert worker is not first and worker.local_reads and original in worker.read_roots
        reviewer = loop.cell(spec, repo)
        assert reviewer is not review and original not in reviewer.read_roots
    finally:
        work._sessions.pop(str(repo)).close()
        loop.close_cell("project", 12)
