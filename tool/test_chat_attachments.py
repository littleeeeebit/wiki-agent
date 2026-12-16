"""Local reads and compatibility with stored references."""

import hashlib
import io
import json
from pathlib import Path
import subprocess
import wave

import pytest

from agent import ChatSession, antigravity, read_tools
from agent.antigravity_acp import Session
from common import paths
from main import channels, chat_attachments as files, connect, query, specs, work
from test_main import client, no_machine_settings  # noqa: F401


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


def test_upload_routes_removed_and_old_previews_survive(tmp_path, monkeypatch):
    repo = tmp_path / "project"
    monkeypatch.setattr(query, "current_repo", lambda: repo)
    monkeypatch.setattr(paths, "RAW", tmp_path / "raw")
    monkeypatch.setattr(specs, "SPECS", paths.RAW / "specs")
    web = client()
    for url in ("/api/attachments/next", "/api/work/attachments", "/api/specs/example/attachments"):
        assert web.post(url).status_code in (404, 405)
    for model in (query.Say, work.Order, work.Queued):
        assert "attachments" not in model.model_fields
    bid = "a" * 32
    sent = files.home(repo, "next") / "sent" / bid
    sent.mkdir(parents=True)
    data = picture()
    (sent / "image.png").write_bytes(data)
    row = {"id": bid, "skipped": 0, "items": [{"images": ["image.png"], "audio": [], "original": "image.png"}]}
    files.write_manifest(sent, row)
    assert web.get(f"/api/attachment-preview/next/{bid}/image.png").content == data
    files.promote(specs.SPECS, repo, "example", "next", [row])
    files.clear(repo, "next")
    assert (specs.SPECS / repo.name / "example/attachments" / bid / "image.png").read_bytes() == data


def test_connected_paths_in_chat_and_work(tmp_path, monkeypatch):
    repo, decoy = tmp_path / "app", tmp_path / "other repo"
    other = tmp_path / "elsewhere" / decoy.name
    for path in (repo, decoy, other):
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        (path / ".wiki").mkdir()
        (path / connect.ADAPTER).write_bytes(b"")
    monkeypatch.setattr(channels, "WORKSPACE", tmp_path)
    monkeypatch.setattr(channels, "MAINTENANCE", False)
    monkeypatch.setattr(connect, "RECORDS", tmp_path / "records")
    connect.keep(other.name, path=str(other), id=connect.identity(other, make=True))
    monkeypatch.setattr(query, "current_repo", lambda: repo)
    monkeypatch.setattr(query, "config", lambda _: {"model": "agy:fixture", "effort": ""})
    monkeypatch.setattr(paths, "RAW", tmp_path / "raw")
    for chat in (query.session("next"), work.session(repo, "agy:fixture", "", repo=repo)):
        assert chat.local_reads and json.dumps(str(other)) in chat.system
        assert json.dumps(str(decoy)) not in chat.system and not chat.read_roots
    assert not (paths.RAW / "chat-attachments").exists()
    (other / ".git" / connect.ID).unlink()
    assert json.dumps(str(decoy)) not in channels.local_read_note(repo)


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


def test_broad_local_grep_skips_ignored_trees_but_explicit_search_can_read_them(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.setattr(paths, "RAW", tmp_path / "records")
    (tmp_path / ".gitignore").write_bytes(b"generated/\n")
    for name in ("tracked", "draft", "generated/output", "records/history", ".env"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"needle")
    subprocess.run(["git", "-C", str(tmp_path), "add", "tracked"], check=True)
    chat = ChatSession(tmp_path, model="codex:test", tools="Grep", local_reads=True)
    policy = dict(repo=str(tmp_path), tools=["Grep"], verification=None, write=False, evidence={}, local_reads=True)
    for pattern, expected in [("**/*", {"tracked", "draft"}), ("generated/*", {"generated/output"})]:
        args = {"text": "needle", "pattern": pattern}
        item, success = read_tools.dynamic(chat, "repo_grep", args)
        assert success and set(item["text"].splitlines()) == {f"{name}:1: needle" for name in expected}
        reply = antigravity.read_response({"method": "tools/call", "id": 1,
                                           "params": {"name": "repo_grep", "arguments": args}}, policy)
        assert reply["result"]["content"][0]["text"] == item["text"]


def test_slow_local_grep_reports_incomplete_search(tmp_path, monkeypatch):
    (tmp_path / "file").write_bytes(b"needle")
    monkeypatch.setattr(read_tools, "SEARCH_SECONDS", 0)
    assert "검색 시간 제한" in read_tools.call(tmp_path, "repo_grep", {"text": "needle"}, local_reads=True)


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
def test_native_picture_without_converters(tmp_path, suffix, data):
    path = tmp_path / ("photo." + suffix)
    path.write_bytes(data)
    assert read_tools.image(tmp_path, {"path": path.name}, local_reads=True)[1] == data
    path.write_bytes(b"invalid")
    with pytest.raises(ValueError):
        read_tools.image(tmp_path, {"path": path.name}, local_reads=True)


@pytest.mark.parametrize("suffix, data, mime", [
    ("WAV", sound(), "audio/wav"), ("MP3", b"ID3bytes", "audio/mpeg"), ("OGG", b"OggSbytes", "audio/ogg"),
    ("FLAC", b"fLaCbytes", "audio/flac"), ("M4A", b"0000ftypM4A ", "audio/mp4"),
], ids=["wav", "mp3", "ogg", "flac", "m4a"])
def test_native_audio_without_ffmpeg_and_acp(tmp_path, suffix, data, mime):
    clip = tmp_path / ("clip." + suffix)
    clip.write_bytes(data)
    assert read_tools.audio(tmp_path, {"path": clip.name}, local_reads=True) == (mime, data)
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
    assert "tracked documents only" not in prompt
    outside = tmp_path / "connected" / "source.txt"
    outside.parent.mkdir()
    outside.write_bytes(b"external source")
    for tool, args, expected in (
        ("repo_glob", {"pattern": str(outside.parent / "**/*")}, outside.as_posix()),
        ("repo_read", {"path": str(outside)}, "external source"),
    ):
        item, success = read_tools.dynamic(chat, tool, args)
        assert success and expected in item["text"]
    chat.local_reads = False
    assert not read_tools.dynamic(chat, "repo_read", {"path": str(outside)})[1]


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
