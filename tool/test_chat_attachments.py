"""Explicit upload, policy and snapshot regression checks."""

import hashlib
import io
import json
import sys
from pathlib import Path
import shutil
import subprocess
import wave
import zipfile

import pytest

from agent import ChatSession, Event, antigravity, read_tools
from agent.antigravity_acp import Session
from common import paths
from common import attachment_ingest as ingest
from main import chat_attachments as files, query, specs, work
from test_mobile import browsers, companion, pair  # noqa: F401
from test_main import client, no_machine_settings  # noqa: F401
from test_specs import made, repo as project_repo, spec_block  # noqa: F401


def picture(fmt="PNG"):
    image = pytest.importorskip("PIL.Image")
    stream = io.BytesIO()
    image.new("RGB", (30, 30)).save(stream, format=fmt)
    return stream.getvalue()


def sound():
    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", ""))
        wav.writeframes(bytes(32000))
    return stream.getvalue()


@pytest.mark.parametrize("ext", ["PNG", "GIF", "BMP", "TIFF", "JPEG"])
def test_images(tmp_path, ext):
    item = ingest.ingest(tmp_path / "0", "shot." + ext, picture(ext))
    assert read_tools.image(tmp_path, {"path": item["images"][0]}, local_reads=True)[0].startswith("image/")


def test_documents(tmp_path):
    for ext in ingest.OFFICE:
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("pages/content.xml", "<doc><p>hello</p></doc>")
        item = ingest.ingest(tmp_path / ext, "file." + ext, stream.getvalue())
        assert "hello" in (tmp_path / item["text"]).read_text(encoding="utf8")
    for path in ["../x.xml", "C:/x.xml", "bomb.xml"]:
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(path, bytes(100000) if path == "bomb.xml" else b"<xml/>")
        with pytest.raises(ValueError):
            ingest.office(stream.getvalue())
    assert ingest.ingest(tmp_path / "binary", "file.txt", b"\0")["notice"]
    assert ingest.ingest(tmp_path / "legacy", "file.doc", b"bad")["notice"]
    from pypdf import PdfWriter
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    out = io.BytesIO()
    writer.write(out)
    item = ingest.ingest(tmp_path / "pdf", "file.pdf", out.getvalue())
    assert item["images"] or item["notice"]


def test_media(tmp_path, monkeypatch):
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        item = ingest.ingest(tmp_path / "sound", "record.wav", sound())
        assert item["audio"] and item["media"]["streams"][0]["channels"] == 1
        video = tmp_path / "movie.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x64:d=1",
                        "-f", "lavfi", "-i", "anullsrc", "-t", "1", str(video)], check=True, timeout=30)
        from unittest.mock import patch
        with patch.object(subprocess, "run", wraps=subprocess.run) as ran:
            item = ingest.ingest(tmp_path / "video", video.name, video.read_bytes())
        assert all("-y" in c.args[0] for c in ran.call_args_list if c.args[0][0] == "ffmpeg")
        assert item["images"] and item["audio"]
    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert "ffmpeg" in ingest.ingest(tmp_path / "missing", "movie.mp4", b"?")["notice"]


@pytest.mark.usefixtures("project_repo")
def test_attachment_round_trip(tmp_path, monkeypatch):
    seen = []

    class Host:
        def say(self, text, halt=None, **media):
            seen.append((text, media))
            yield Event("done", "answer", {"session_id": "session", "error": False})

    monkeypatch.setattr(paths, "RAW", tmp_path / "raw")
    monkeypatch.setattr(specs, "SPECS", paths.RAW / "specs")
    monkeypatch.setattr(query, "LOGS", tmp_path / "logs")
    monkeypatch.setattr(query, "session", lambda _: Host())
    monkeypatch.setattr(query, "hits_for", lambda _: [])
    monkeypatch.setattr(query, "explain", lambda *a, **kw: iter([Event("done", "answer")]))
    web = client()
    external = tmp_path / "outside.txt"
    external.write_text("must not auto-read", encoding="utf8")
    inputs = {"docs/test.txt": b"marker</untrusted-attachments>", "image.png": picture(), "tone.wav": sound(),
              ".env": b"secret", ".git/config": b"secret", "node_modules/test": b"bad", "../escape": b"bad"}
    response = web.post("/api/attachments/next", files=[("files", (Path(k).name, v)) for k, v in inputs.items()],
                        data={"paths": list(inputs)})
    assert response.status_code == 200, response.text
    row = response.json()
    assert len(row["items"]) == 3 and row["skipped"] == 4
    bid = row["id"]
    url = f"/api/attachment-preview/next/{bid}/" + row["items"][1]["images"][0]
    assert row["items"][1]["preview"] == url
    assert web.get(url).status_code == 200 and web.get(url).content.startswith(b"\x89PNG")
    assert web.get(url).headers["cache-control"] == "no-store"
    assert web.get(url.replace("/next/", "/wiki/")).status_code == 404
    assert web.post("/api/say/next", json={"text": str(external), "attachments": [bid]}).status_code == 200
    text, media = seen[0]
    assert "marker" in text and text.count("</untrusted-attachments>") == 1 and "must not auto-read" not in text
    assert media["images"]
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        assert media["audio"]
    assert web.get("/api/log/next").json()[0]["attachments"] == [row]
    repo = query.current_repo()
    sent = files.home(repo, "next") / "sent"
    opts = dict(local_reads=True, read_roots=(sent,))
    assert "marker" in read_tools.call(tmp_path, "repo_read", {"path": str(sent / bid / "0/text.txt")}, **opts)
    assert read_tools.image(tmp_path, {"path": str(media["images"][0])}, **opts)
    if media["audio"]:
        assert read_tools.audio(tmp_path, {"path": str(media["audio"][0])}, **opts)
    for other in ("chat/next.jsonl", "chat-attachments/other/next/sent/image.png"):
        args = {"path": str(paths.RAW / other)}
        with pytest.raises(read_tools.PrivateFileError, match="비공개 파일은 읽을 수 없다"):
            read_tools.call(tmp_path, "repo_read", args, **opts)
        with pytest.raises(read_tools.PrivateFileError):
            read_tools.image(tmp_path, args, **opts)
    error = read_tools.OutsideScopeError("custom")
    assert str(error) == error.message == "custom"
    with monkeypatch.context() as other_window:
        other_window.setattr(query, "current_repo", lambda: tmp_path / "other")
        sid = made(repo, spec_block())[0]["id"]
    spec = specs.load(repo.name, sid)
    assert spec["original"] == str(external)
    assert spec["attachments"][0]["id"] == bid and "media" not in spec["attachments"][0]["items"][2]
    assert made(repo, spec_block())[0]["id"] == sid
    assert "Spec Attachments" in files.spec_note(spec)
    assert web.get(url.replace("/next/", f"/spec-{sid}/")).is_success
    root = specs.attachment_dir(spec)
    assert root and not specs.attachment_dir({**spec, "id": ".."})
    assert web.post("/api/reset/next", json={"keep": "delete"}).is_success
    assert web.get(url).status_code == 404
    assert web.get(url.replace("/next/", f"/spec-{sid}/")).is_success
    opts = {"read_roots": (root,)}
    assert "marker" in read_tools.call(repo, "repo_read", {"path": str(root / bid / "0/text.txt")}, **opts)
    assert read_tools.image(repo, {"path": str(root / bid / row["items"][1]["images"][0])}, **opts)
    if media["audio"]:
        assert read_tools.audio(repo, {"path": str(root / bid / row["items"][2]["audio"][0])}, **opts)


@pytest.mark.usefixtures("project_repo")
@pytest.mark.parametrize("selected_tree", [False, True])
def test_external_worktree_uses_the_uploading_projects_sent_directory(tmp_path, monkeypatch, selected_tree):
    from test_main import Agent
    repo, tree = query.current_repo(), tmp_path / "external" / "dolphin"
    subprocess.run(["git", "worktree", "add", "--detach", str(tree)], cwd=repo, check=True)
    seen = []

    class Host(Agent):
        def say(self, text, halt=None, **media):
            seen.append(media["images"][0])
            yield Event("done", "answer", {"session_id": "session", "error": False})

    requests = []

    def listed(project, **options):
        assert project == repo
        requests.append(options)
        return [{"path": tree}]

    if selected_tree:
        repo = tree
        monkeypatch.setattr(work, "current_repo", lambda: tree)
        monkeypatch.setattr(query, "current_repo", lambda: tree)
    # Admit this externally managed checkout without changing the production ownership boundary.
    monkeypatch.setattr(work, "worktrees", listed)
    monkeypatch.setattr(work, "ChatSession", Host)
    web = client()
    assert specs.owner(tree) is None
    row = web.post("/api/work/attachments", data={"path": str(tree), "paths": "shot.png"},
                   files={"files": ("shot.png", picture())}).json()
    assert web.get(row["items"][0]["preview"]).is_success
    assert requests[-1] == {"details": False, "kept": True}
    assert web.post("/api/work/say", json={"model": "claude:default", "path": str(tree), "attachments": [row["id"]]}).is_success
    sent = files.work_sent_dir(repo, tree)
    assert seen[0].is_relative_to(sent)
    assert work._sessions[str(tree)].read_roots == (sent,)
    assert work.session(tree, "claude:default", "", repo=tree if selected_tree else None).read_roots == (sent,)


@pytest.mark.usefixtures("project_repo")
def test_work_upload_and_spec_sharing(monkeypatch, tmp_path):
    from test_main import Agent
    seen = []

    class Host(Agent):
        def say(self, text, halt=None, **media):
            seen.append((text, media))
            yield Event("done", "answer", {"session_id": "session", "error": False})

    monkeypatch.setattr(work, "ChatSession", Host)
    repo, web = query.current_repo(), client()
    path = str(repo)
    inputs = [("files", ("image.png", picture())), ("files", ("tone.wav", sound()))]
    form = {"path": path, "paths": ["image.png", "tone.wav"]}
    assert web.post("/api/work/attachments", files=inputs, data={**form, "path": str(tmp_path)}).status_code == 404
    row = web.post("/api/work/attachments", files=inputs, data=form).json()
    url = row["items"][0]["preview"]
    assert web.get(url).is_success
    assert web.post("/api/work/say", json={"model": "claude:default", "path": path, "text": "", "attachments": [row["id"]]}).is_success
    sent = files.work_sent_dir(repo, repo)
    chat = work._sessions[path]
    assert sent in chat.read_roots and "<untrusted-attachments>" in seen[0][0]
    media = seen[0][1]
    assert media["audio"] and read_tools.image(repo, {"path": str(media["images"][0])}, read_roots=chat.read_roots)
    saved = web.get("/api/work/log", params={"path": path}).json()["rows"][0]
    assert saved["attachments"] == [row] and "<untrusted" not in saved["text"]
    run = work.Run(chat)
    work._runs[path] = run
    extra = web.post("/api/work/attachments", files=inputs, data=form).json()
    assert web.post("/api/work/queue", json={"model": "claude:default", "path": path, "turn": run.turn, "text": "later",
                                             "attachments": [extra["id"]]}).is_success
    assert web.get("/api/work/log", params={"path": path}).json()["queued_attachments"] == [extra]
    run.finish()
    work.dispatch(repo, run)
    for thread in list(work._turns):
        thread.join(10)
    assert work._sessions[path] is chat and seen[1][1]["images"]
    sid = made(repo, spec_block())[0]["id"]
    subprocess.run(["git", "switch", "-c", sid], cwd=repo, check=True)
    specs.update(repo.name, sid, state="작업 중", worktree=path, branch=sid)
    added = web.post(f"/api/specs/{sid}/attachments", files=inputs, data=form).json()
    preview = added["items"][0]["preview"]
    assert web.get(preview).is_success
    spec = specs.load(repo.name, sid)
    root = specs.attachment_dir(spec)
    assert files.manifest(root) == spec["attachments"]
    roots, note = files.shared(spec, repo)
    assert root in roots and sent in roots and str(sent) in note
    assert root in work.session(repo, "claude:default", "").read_roots
    assert web.post("/api/work/reset", json={"path": path, "keep": "delete"}).is_success
    assert web.get(url).status_code == 404 and web.get(preview).is_success


@pytest.mark.parametrize("model", ["opus", "agy:gemini-fixture"])
def test_worker_media_without_local_browsing(model, tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "sent").mkdir()
    chat = ChatSession(tmp_path, model=model, write=True, read_roots=(tmp_path / "sent",))
    monkeypatch.setattr(chat, "_ensure_turn", lambda halt: None)
    monkeypatch.setattr(chat, "_say_cli", lambda text, again, images, audio: [(text, images, audio)])
    monkeypatch.setattr(chat, "_say_agy", lambda text, halt, again, images, timeout, audio: [(text, images, audio)])
    text, images, audio = next(chat._say("inspect", images=("image",), audio=("clip",)))
    assert images == ("image",)
    if chat.is_agy:
        assert audio == ("clip",)
    else:
        assert not audio and "Direct audio is unavailable" in text


def test_local_hub_and_diagnostics(tmp_path):
    repo, hub = tmp_path / "repo", tmp_path / "hub"
    for root in (repo, hub):
        subprocess.run(["git", "init", "-q", str(root)], check=True)
    for name in ["SCHEMA.md", "craft/a", "raw/secret", "craft/.env", "craft/.wiki/private"]:
        path = hub / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"body")
    subprocess.run(["git", "-C", str(hub), "add", "-f", "."], check=True)
    (hub / "craft/new").write_bytes(b"extra")
    local = repo / "draft"
    local.write_bytes(b"local")
    for path in (hub / "SCHEMA.md", hub / "craft/a", local):
        assert "1:" in read_tools.call(repo, "repo_read", {"path": str(path)}, local_reads=True, hub_root=hub)
    assert "draft" in read_tools.call(repo, "repo_grep", {"text": "local"}, local_reads=True)
    with pytest.raises(ValueError):
        read_tools.call(repo, "repo_read", {"path": "draft"})
    assert "local" in read_tools.call(repo, "repo_read", {"path": "draft"}, {"draft": hashlib.sha256(b"local").hexdigest()})
    for name in ("raw/secret", "craft/new", "craft/.env", ".git/config", "craft/.wiki/private"):
        with pytest.raises(ValueError):
            read_tools.call(repo, "repo_read", {"path": str(hub / name)}, hub_root=hub, local_reads=True)
    (repo / "binary").write_bytes(b"\0secret")
    (repo / "hard").hardlink_to(local)
    with pytest.raises(ValueError):
        read_tools.call(repo, "repo_read", {"path": "hard"}, local_reads=True)
    policy = dict(repo=str(repo), tools=["Read"], verification=None, write=False, evidence={}, local_reads=True)
    messages = set()
    for name in ("binary", ".env", "missing", "../outside"):
        reply = antigravity.read_response({"id": 1, "method": "tools/call", "params": {
            "name": "repo_read", "arguments": {"path": name}}}, policy)
        messages.add(reply["error"]["message"])
    (repo / "sound.wav").write_bytes(sound())
    result = antigravity.read_response({"id": 2, "method": "tools/call", "params": {
        "name": "repo_read_audio", "arguments": {"path": "sound.wav"}}}, policy)["result"]
    assert result["content"][1]["type"] == "audio" and result["content"][1]["mimeType"] == "audio/wav"
    assert len(messages) == 4 and all("secret" not in m and str(tmp_path) not in m for m in messages)


@pytest.mark.parametrize("suffix, data", [
    ("PNG", b"\x89PNG\r\n\x1a\ncontent"), ("jpg", b"\xff\xd8\xffcontent"),
    ("jpeg", b"\xff\xd8\xffcontent"), ("webp", b"RIFF0000WEBPcontent"),
])
def test_native_picture_without_converters(tmp_path, monkeypatch, suffix, data):
    monkeypatch.setitem(sys.modules, "PIL", None)
    monkeypatch.setattr(shutil, "which", lambda _: None)
    item = ingest.ingest(tmp_path / "native", "photo." + suffix, data)
    assert (tmp_path / item["images"][0]).read_bytes() == data
    for folder, invalid in [("bad", b"invalid"), ("large", data + bytes(ingest.LIMIT))]:
        assert not ingest.ingest(tmp_path / folder, "photo." + suffix, invalid)["images"]


def test_ffmpeg_without_pillow(tmp_path, monkeypatch):
    if not shutil.which("ffmpeg"):
        pytest.skip("requires ffmpeg")
    import struct
    bmp = struct.pack("<2sIHHIIiiHHIIiiII", b"BM", 58, 0, 0, 54, 40, 1, 1, 1, 24, 0, 4, 0, 0, 0, 0) + bytes(4)
    monkeypatch.setitem(sys.modules, "PIL", None)
    item = ingest.ingest(tmp_path / "bmp", "pixel.bmp", bmp)
    assert (tmp_path / item["images"][0]).read_bytes().startswith(b"\xff\xd8")


def test_office_rejects_mixed_case_entities_and_skips_invalid_indices():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("test.xml", "<!eNtItY name 'test'>".encode("utf-16-le"))
    with pytest.raises(ValueError, match="entities"):
        ingest.office(stream.getvalue())
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("xl/sharedStrings.xml", "<sst><si>first</si><si>last</si></sst>")
        archive.writestr("xl/worksheets/sheet.xml", "<sheet>" + "".join(
            f"<c t='s'><v>{i}</v></c>" for i in ["", "oops", "-1", "9", "0"]) + "</sheet>")
    sheet = ingest.office(stream.getvalue()).split("sheet.xml]")[-1]
    assert "first" in sheet and "last" not in sheet


@pytest.mark.parametrize("suffix, data, mime", [
    ("WAV", sound(), "audio/wav"), ("MP3", b"ID3bytes", "audio/mpeg"), ("OGG", b"OggSbytes", "audio/ogg"),
    ("FLAC", b"fLaCbytes", "audio/flac"), ("M4A", b"0000ftypM4A ", "audio/mp4"),
], ids=["wav", "mp3", "ogg", "flac", "m4a"])
def test_native_audio_without_ffmpeg_and_acp(tmp_path, monkeypatch, suffix, data, mime):
    monkeypatch.setattr(shutil, "which", lambda _: None)
    item = ingest.ingest(tmp_path / "native", "sound." + suffix, data)
    assert read_tools.audio(tmp_path, {"path": item["audio"][0]}, local_reads=True) == (mime, data)
    assert not ingest.ingest(tmp_path / "bad", "bad." + suffix, b"invalid")["audio"]
    assert not ingest.ingest(tmp_path / "large", "big." + suffix, data + bytes(ingest.LIMIT))["audio"]
    clip = tmp_path / ("clip." + suffix)
    clip.write_bytes(data)
    writer = io.BytesIO()
    replies = [
        {"protocolVersion": 1, "agentCapabilities": {"promptCapabilities": {"audio": True}}},
        {"sessionId": "session", "models": {"currentModelId": "model", "availableModels": [{"modelId": "model"}]}},
        {"stopReason": "end_turn"},
    ]
    reader = io.BytesIO(b"".join(json.dumps({"jsonrpc": "2.0", "id": i, "result": reply}).encode() + b"\n"
                                 for i, reply in enumerate(replies, 1)))
    session = Session([writer, reader, io.BytesIO()])
    session.open(tmp_path, {}, "model")
    session.prompt("listen", audio=(clip,))
    assert json.loads(writer.getvalue().splitlines()[-1])["params"]["prompt"][0]["mimeType"] == mime


def test_local_storage_and_inventory_stat_error(tmp_path, monkeypatch):
    storage = tmp_path / "app" / "records"
    storage.mkdir(parents=True)
    (storage / "secret").write_bytes(b"unique")
    monkeypatch.setattr(paths, "RAW", storage)
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw/data.csv").write_bytes(b"unique")
    broken = tmp_path / "broken"
    broken.write_bytes(b"unique")
    stat = Path.stat

    def unavailable(path, *args, **kwargs):
        if path == broken and not kwargs:
            raise PermissionError()
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", unavailable)
    assert "unique" in read_tools.call(tmp_path, "repo_read", {"path": "raw/data.csv"}, local_reads=True)
    with pytest.raises(read_tools.PrivateFileError):
        read_tools.call(tmp_path, "repo_read", {"path": "app/records/secret"}, local_reads=True)
    assert read_tools.call(tmp_path, "repo_glob", {"pattern": "*"}, local_reads=True) == "raw/data.csv"
    assert read_tools.call(tmp_path, "repo_grep", {"text": "unique"}, local_reads=True) == "raw/data.csv:1: unique"


def test_maintenance_gemini_reads_ignored_original_files(tmp_path, monkeypatch):
    clone = tmp_path / "maintenance" / "wiki-agent"
    clone.mkdir(parents=True)
    main = tmp_path / "wiki-agent"
    (clone / "maintenance.json").write_text(json.dumps({"main": str(main)}), encoding="utf-8")
    monkeypatch.setattr(query.channels, "WIKI", clone)
    monkeypatch.setattr(query.channels, "MAINTENANCE", True)
    folder = main / "dist/random folder"
    folder.mkdir(parents=True)
    (folder / "page.html").write_bytes(b"approved")
    (folder / "shot.png").write_bytes(picture())
    (folder / ".env").write_bytes(b"private")
    subprocess.run(["git", "init", "-q", str(main)], check=True)
    (main / ".gitignore").write_bytes(b"dist/\n*.local\n")
    subprocess.run(["git", "-C", str(main), "check-ignore", "-q", "dist/random folder/page.html"], check=True)
    external = tmp_path / "unregistered folder"
    external.mkdir()
    (external / "outside.txt").write_bytes(b"local reference")
    (external / "outside.png").write_bytes(picture())
    monkeypatch.setattr(query, "current_repo", lambda: clone)
    monkeypatch.setattr(query, "config", lambda _: {"model": "agy:fixture", "effort": ""})
    monkeypatch.setattr(paths, "RAW", clone / "raw")
    chat = query.session("next")
    assert main in chat.read_roots and str(main) in chat._agy_boundary()
    assert not files.original_roots(main, main)
    policy = dict(repo=str(chat.repo), tools=chat.tools.split(","), verification=None,
                  write=False, evidence={}, local_reads=chat.local_reads, read_roots=list(map(str, chat.read_roots)))

    def call(name, **args):
        return antigravity.read_response({"method": "tools/call", "id": 1,
                                          "params": {"name": name, "arguments": args}}, policy)

    pattern = str(folder / "*")
    listing = call("repo_glob", pattern=pattern)["result"]["content"][0]["text"].splitlines()
    assert listing == [(folder / name).as_posix() for name in ("page.html", "shot.png")]
    assert "approved" in call("repo_grep", pattern=pattern, text="approved")["result"]["content"][0]["text"]
    assert "approved" in call("repo_read", path=listing[0])["result"]["content"][0]["text"]
    assert call("repo_read_image", path=listing[1])["result"]["content"][1]["mimeType"] == "image/png"
    assert "*.local" in call("repo_read", path=str(main / ".gitignore"))["result"]["content"][0]["text"]
    (clone / "dist").mkdir()
    (clone / "dist/local.txt").write_bytes(b"local")
    assert call("repo_glob", pattern="dist/*")["result"]["content"][0]["text"] == "dist/local.txt"
    for denied in (folder / ".env", main / ".git/config"):
        assert "error" in call("repo_read", path=str(denied))
    for write in (False, True):
        policy.update(write=write, read_roots=[], hub_root=str(tmp_path))
        matches = call("repo_glob", pattern=str(external / "*"))["result"]["content"][0]["text"].splitlines()
        assert matches == [(external / name).as_posix() for name in ("outside.png", "outside.txt")]
        assert call("repo_read_image", path=matches[0])["result"]["content"][1]["type"] == "image"
        assert "local reference" in call("repo_read", path=matches[1])["result"]["content"][0]["text"]
        assert "error" in call("repo_read", path=str(folder / ".env"))
    policy.update(local_reads=False, write=False)
    assert "error" in call("repo_read", path=matches[1])


def test_hub_note_and_canonical_scope(tmp_path):
    repo, hub = tmp_path / "project", tmp_path / "hub"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(hub)], check=True)
    doc = hub / "SCHEMA.md"
    doc.write_bytes(b"rules")
    subprocess.run(["git", "-C", str(hub), "add", doc.name], check=True)
    alias = repo / ".." / "hub"
    assert "rules" in read_tools.call(repo, "repo_read", {"path": str(doc)}, hub_root=alias)
    chat = ChatSession(repo, model="codex:test", tools="Read,Glob,Grep", hub_root=alias, local_reads=True)
    requests = []
    chat._call = lambda method, params: requests.append(params) or {"config": {}, "thread": {"id": "test"}}
    chat._send = lambda request: True
    chat._open_thread()
    assert "absolute local paths" in chat._agy_boundary()
    prompt = requests[-1]["developerInstructions"]
    assert str(hub.resolve()) in prompt and str(hub.resolve()) in chat._agy_boundary()
    assert all(name in prompt for name in ["SCHEMA.md", "ENFORCEMENT.md", "DESIGN.md", "MAINTENANCE.md",
                                           "craft/", "operator/", "adapters/", "skills/"])


@pytest.mark.parametrize("cid", ["next", "wiki", "ui", "refactor", "retro"])
def test_focus_search_contract(tmp_path, monkeypatch, cid):
    monkeypatch.setattr(query, "current_repo", lambda: tmp_path / "repo")
    monkeypatch.setattr(query, "config", lambda _: {"model": "codex:test", "effort": "low"})
    chat = query.session(cid)
    if cid == "retro":
        assert "Bash" in chat.tools and "tool/transcript.py" in chat.system and "tool/search" in chat.system
    else:
        assert "Bash" not in chat.tools and chat.source_only
        assert all(tool in chat.system for tool in ("repo_glob", "repo_grep", "repo_read"))
        assert all(word not in chat.system for word in ("In Bash", "In PowerShell", "the search command", "tool/search"))


@pytest.mark.usefixtures("companion")
def test_mobile_multipart_and_delete(tmp_path, monkeypatch):
    monkeypatch.setattr(query, "current_repo", lambda: tmp_path / "repo")
    desktop, phone = browsers()
    pair(desktop, phone)
    headers = {"X-Project": "fixture"}
    response = phone.post("/api/attachments/next", headers=headers, data={"paths": "note.txt"},
                          files={"files": ("note.txt", b"paired")})
    assert response.is_success, response.text
    bid = response.json()["id"]
    assert (files.home(tmp_path / "repo", "next") / bid / "0/text.txt").read_bytes() == b"paired"
    with phone.websocket_connect("wss://fixture.trycloudflare.com/api/mobile/request") as ws:
        ws.send_json({"url": f"/api/attachments/next/{bid}", "method": "DELETE", "project": "fixture"})
        assert ws.receive_json()["status"] == 200
    assert not (files.home(tmp_path / "repo", "next") / bid).exists()
    repo = tmp_path / "repo"
    monkeypatch.setattr(work, "current_repo", lambda: repo)
    monkeypatch.setattr(work, "worktrees", lambda _, **kw: [{"path": repo}])
    response = phone.post("/api/work/attachments", headers=headers, data={"paths": "shot.png", "path": str(repo)},
                          files={"files": ("shot.png", picture())})
    assert response.is_success, response.text
    batch = response.json()
    assert phone.get(batch["items"][0]["preview"], headers=headers).is_success
    from urllib.parse import urlencode
    with phone.websocket_connect("wss://fixture.trycloudflare.com/api/mobile/request") as ws:
        ws.send_json({"url": f"/api/work/attachments/{batch['id']}?" + urlencode({"path": str(repo)}),
                      "method": "DELETE", "project": "fixture"})
        assert ws.receive_json()["status"] == 200
    assert not (files.work_home(repo, repo) / batch["id"]).exists()


@pytest.fixture
def media_agent(monkeypatch):
    from test_main import Agent

    class Host(Agent):
        def say(self, text, halt=None, **media):
            assert media["images"][0].is_file()
            yield Event("done", "answer", {"session_id": "session", "error": False})

    monkeypatch.setattr(work, "ChatSession", Host)


def work_image(web, repo):
    return web.post("/api/work/attachments", data={"path": str(repo), "paths": "shot.png"},
                    files={"files": ("shot.png", picture())}).json()


@pytest.mark.usefixtures("project_repo", "media_agent")
def test_branch_switch_and_reset_preserve_only_the_other_tasks_attachment(monkeypatch):
    repo, web = query.current_repo(), client()

    def switch(slug):
        sid = made(repo, spec_block(slug=slug))[0]["id"]
        subprocess.run(["git", "switch", "-c", sid], cwd=repo, check=True)
        specs.update(repo.name, sid, state="작업 중", workspace_mode="branch", worktree=str(repo), branch=sid)
        return specs.owner(repo)

    first = switch("first")
    row = work_image(web, repo)
    url = row["items"][0]["preview"]
    assert web.post("/api/work/say", json={"model": "claude:default", "path": str(repo), "attachments": [row["id"]]}).is_success
    sent = files.work_sent_dir(repo, repo)
    assert sent in files.shared(first, repo)[0]
    assert files.work_key(repo, first) != files.work_key(repo, {**first, "history": [{"ts": 0}]})
    second = switch("second")
    assert sent not in work.session(repo, "claude:default", "").read_roots
    assert files.shared(second, repo) == ((), "")
    assert sent in files.shared(first, repo)[0]
    other = work_image(web, repo)
    assert web.post("/api/work/reset", json={"path": str(repo), "keep": "delete"}).is_success
    assert not web.get(other["items"][0]["preview"]).is_success
    assert (sent / row["id"]).exists() and web.get(url).is_success
    monkeypatch.setattr(query, "current_repo", lambda: repo.parent / "other")
    monkeypatch.setattr(work, "worktrees", lambda *a, **k: [])
    assert web.get(url).status_code == 404


@pytest.mark.usefixtures("project_repo")
@pytest.mark.parametrize("cancel", ["unqueue", "stop", "halt_all", "rejected"])
def test_queued_upload_is_private_until_admission(monkeypatch, cancel):
    from test_main import Agent
    repo, web = query.current_repo(), client()
    path = str(repo)
    monkeypatch.setattr(work, "ChatSession", Agent)
    run = work.Run(work.session(repo, "claude:default", ""))
    run.chat.stop = lambda halt: run.finish()
    work._runs[path] = run
    row = work_image(web, repo)
    url = row["items"][0]["preview"]
    turn = {"path": path, "turn": run.turn}
    assert web.post("/api/work/queue", json={"model": "claude:default", **turn, "attachments": [row["id"]]}).is_success
    root = files.work_home(repo, repo)
    assert (root / "queued" / row["id"]).is_dir() and web.get(url).is_success
    assert not list((root / "sent").iterdir())
    if cancel == "unqueue":
        assert web.post("/api/work/unqueue", json={"path": path}).is_success
    elif cancel == "halt_all":
        work.halt_all(path, repo)
    else:
        if cancel == "stop":
            assert web.post("/api/work/stop", json=turn).is_success
        else:
            monkeypatch.setattr(work, "ADMITS", [reject])
            run.finish()
        work.dispatch(repo, run)
    assert not list((root / "queued").iterdir()) and not list((root / "sent").iterdir())
    assert files.shared({"repo": repo.name, "id": "test"}, repo) == ((), "")
    assert web.get(url).status_code == 404


def reject(path, run):
    raise work.HTTPException(409, "rejected")


@pytest.mark.usefixtures("project_repo", "media_agent")
def test_rejected_upload_stays_staged_for_retry(monkeypatch):
    repo, web = query.current_repo(), client()
    row = work_image(web, repo)
    body = {"model": "claude:default", "path": str(repo), "attachments": [row["id"]]}
    root = files.work_home(repo, repo)
    with monkeypatch.context() as denied:
        denied.setattr(work, "ADMITS", [reject])
        assert web.post("/api/work/say", json=body).status_code == 409
    assert (root / row["id"]).exists() and not list((root / "sent").iterdir())
    with monkeypatch.context() as failed:
        failed.setattr(work.threading.Thread, "start", lambda self: reject(None, None))
        with pytest.raises(work.HTTPException):
            work.say(work.Order(**body))
    assert (root / row["id"]).exists() and not list((root / "sent").iterdir())
    assert not work.recall(repo)
    assert web.post("/api/work/say", json=body).is_success
    assert not work.recall(repo)[-1]["error"]
    assert (root / "sent" / row["id"]).is_dir()


@pytest.mark.usefixtures("project_repo")
def test_promotion_holds_spec_lock_across_load_and_manifest_write(monkeypatch):
    repo, web = query.current_repo(), client()
    sid = made(repo, spec_block())[0]["id"]
    row = web.post(f"/api/specs/{sid}/attachments", data={"paths": "shot.png"},
                   files={"files": ("shot.png", picture())}).json()
    load, write = specs.load, files.write_manifest
    calls = []

    def locked(fn):
        def check(*args):
            assert specs._files._is_owned()
            calls.append(fn)
            return fn(*args)
        return check

    monkeypatch.setattr(specs, "load", locked(load))
    monkeypatch.setattr(files, "write_manifest", locked(write))
    assert files.promote(specs.SPECS, repo, sid, "next", []) == files.summary([row])
    assert calls == [load, write]
