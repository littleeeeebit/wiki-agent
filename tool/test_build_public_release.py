import base64
import hashlib
import json
from argparse import Namespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import build_desktop as desktop
import build_public_release as public


KEY_ID = b"test-key"


def public_key(key):
    return base64.b64encode(b"untrusted comment: minisign public key:\n" +
                            base64.b64encode(b"Ed" + KEY_ID + key.public_key().public_bytes_raw())).decode()


def sign(key, content, comment):
    signature = key.sign(hashlib.blake2b(content).digest())
    return [
        b"untrusted comment: signature",
        base64.b64encode(b"ED" + KEY_ID + signature),
        b"trusted comment: " + comment,
        base64.b64encode(key.sign(signature + comment)),
    ]


@pytest.fixture
def candidate(tmp_path):
    version = "0.1.18"
    out, windows = tmp_path / "out", tmp_path / "windows"
    (out / "android").mkdir(parents=True)
    windows.mkdir()
    exe, signature, latest, apk, _ = public.names(version)
    (out / "android" / apk).write_bytes(b"signed APK fixture")
    for name in (exe, "wiki-agent.exe"):
        (windows / name).write_bytes(name.encode())
    key = Ed25519PrivateKey.generate()
    encoded = base64.b64encode(b"\n".join(sign(key, (windows / exe).read_bytes(), f"version:{version}".encode()))).decode()
    (windows / signature).write_text(encoded, encoding="utf-8")
    public.write_json(windows / latest, {"version": version, "notes": "Release notes",
        "platforms": {"windows-x86_64": {"url": desktop.update_asset_url(desktop.DEFAULT_UPDATE_FEED, version, exe),
                                       "signature": encoded}}})
    return version, out, windows, public_key(key)


@pytest.mark.parametrize("publisher", [None, "Publisher"])
def test_candidate_records_only_publishable_assets_and_publisher_status(candidate, publisher):
    version, out, windows, updater_key = candidate
    public.write_candidate(out, windows, version, 1018, "a" * 40, publisher, True, desktop.DEFAULT_UPDATE_FEED, updater_key)
    assets = out / "assets"
    assert set(p.name for p in assets.iterdir()) == {*public.names(version), "release.json"}
    receipt = json.loads((assets / "release.json").read_text(encoding="utf-8"))
    assert receipt["revision"] == "a" * 40
    assert receipt["windowsPublisher"] == publisher
    notes = (out / "release-notes.md").read_text(encoding="utf-8")
    assert ("may warn or block installation" in notes) == (publisher is None)
    apk = assets / f"wiki-agent-{version}.apk"
    phone = json.loads((assets / "android-update.json").read_text(encoding="utf-8"))
    assert (phone["version"], phone["versionCode"], phone["size"], phone["sha256"]) == (version, 1018, apk.stat().st_size, public.digest(apk))


def test_assembly_never_exposes_a_candidate_with_mismatched_windows_metadata(candidate):
    version, out, windows, updater_key = candidate
    (windows / public.names(version)[1]).write_text("another signature", encoding="utf-8")
    with pytest.raises(ValueError, match="metadata must match"):
        public.write_candidate(out, windows, version, 1018, "a" * 40, "Publisher", True, desktop.DEFAULT_UPDATE_FEED, updater_key)
    assert not (out / "assets").exists()


def test_assembly_rejects_changed_installer_before_approvable_assets_exist(candidate):
    version, out, windows, updater_key = candidate
    (windows / public.names(version)[0]).write_bytes(b"changed installer")
    with pytest.raises(ValueError, match="verify the installer"):
        public.write_candidate(out, windows, version, 1018, "a" * 40, None, True, desktop.DEFAULT_UPDATE_FEED, updater_key)
    assert not (out / "assets").exists()


@pytest.mark.parametrize("character", ["a", "\uac00", '"'], ids=["ascii", "utf8", "json-escape"])
@pytest.mark.parametrize("size", [65_535, 65_536, 65_537])
def test_assembly_limits_the_entire_serialized_android_feed(candidate, tmp_path, character, size):
    version, out, windows, updater_key = candidate
    _, _, latest, apk, feed = public.names(version)
    apk_path = out / "android" / apk
    probe = tmp_path / "empty-notes.json"
    public.write_json(probe, {"version": version, "versionCode": 1018, "size": apk_path.stat().st_size,
                             "sha256": public.digest(apk_path), "notes": ""})
    per_character = len(json.dumps(character, ensure_ascii=False).encode("utf-8")) - 2
    count, remainder = divmod(size - probe.stat().st_size, per_character)
    manifest = json.loads((windows / latest).read_bytes())
    manifest["notes"] = character * count + "a" * remainder
    public.write_json(windows / latest, manifest)
    args = out, windows, version, 1018, "a" * 40, None, True, desktop.DEFAULT_UPDATE_FEED, updater_key
    if size > 65_536:
        with pytest.raises(ValueError, match="65,536-byte limit"):
            public.write_candidate(*args)
        assert (out / "staging" / feed).stat().st_size == size
        assert not (out / "assets").exists()
    else:
        public.write_candidate(*args)
        assert (out / "assets" / feed).stat().st_size == size


def test_public_verifier_refuses_an_oversize_legacy_feed_before_network_io(candidate, monkeypatch):
    version, out, windows, updater_key = candidate
    public.write_candidate(out, windows, version, 1018, "a" * 40, None, True, desktop.DEFAULT_UPDATE_FEED, updater_key)
    assets = out / "assets"
    path = assets / "android-update.json"
    feed = json.loads(path.read_bytes())
    feed["notes"] = "a" * 65_536
    public.write_json(path, feed)
    receipt_path = assets / "release.json"
    receipt = json.loads(receipt_path.read_bytes())
    receipt["sha256"][path.name] = public.digest(path)
    public.write_json(receipt_path, receipt)
    monkeypatch.setattr(public, "anonymous_api", lambda *_: pytest.fail("Contacted the public API before validating the feed"))
    with pytest.raises(ValueError, match="65,536-byte limit"):
        public.verify_public(out, version, public.digest(receipt_path))


@pytest.mark.parametrize("shape", ["extra", "missing", "replacement", "duplicate", "incomplete"])
def test_public_verifier_rejects_any_inventory_other_than_the_approved_six(candidate, monkeypatch, shape):
    version, out, windows, updater_key = candidate
    public.write_candidate(out, windows, version, 1018, "a" * 40, None, True, desktop.DEFAULT_UPDATE_FEED, updater_key)
    filenames = [*public.names(version), "release.json"]
    assets = [{"name": filename, "state": "uploaded"} for filename in filenames]
    additional = {"name": "attachment.txt", "state": "uploaded"}
    if shape == "extra":
        assets.append(additional)
    elif shape == "missing":
        assets.pop()
    elif shape == "replacement":
        assets[-1] = additional
    elif shape == "duplicate":
        assets[-1] = assets[0]
    else:
        assets[-1]["state"] = "new"
    def api(path):
        return {
            f"/commits/v{version}": {"sha": "a" * 40},
            f"/releases/tags/v{version}": {"tag_name": f"v{version}", "draft": False, "prerelease": False, "id": 21},
            "/releases/21/assets?per_page=100": assets,
        }[path]
    monkeypatch.setattr(public, "anonymous_api", api)
    monkeypatch.setattr(public, "anonymous_digest", lambda *_: pytest.fail("Downloaded before checking inventory"))
    with pytest.raises(ValueError, match="inventory does not match"):
        public.verify_public(out, version, public.digest(out / "assets/release.json"))


def test_public_verifier_uses_anonymous_http_for_inventory_and_both_feeds(candidate, monkeypatch):
    version, out, windows, updater_key = candidate
    public.write_candidate(out, windows, version, 1018, "a" * 40, None, True, desktop.DEFAULT_UPDATE_FEED, updater_key)
    files = {entry.name: entry.read_bytes() for entry in (out / "assets").iterdir()}
    routes = {
        f"/commits/v{version}": {"sha": "a" * 40},
        f"/releases/tags/v{version}": {"tag_name": f"v{version}", "draft": False, "prerelease": False, "id": 42},
        "/releases/42/assets?per_page=100": [{"name": name, "state": "uploaded"} for name in files],
    }
    bodies = {path: json.dumps(value).encode() for path, value in routes.items()}
    bodies.update({f"/releases/download/v{version}/{name}": body for name, body in files.items()})
    bodies.update({f"/releases/latest/download/{name}": files[name] for name in ("latest.json", "android-update.json")})
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            if self.path not in bodies:
                self.send_error(404)
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(bodies[self.path])

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        base = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setattr(public, "REPOSITORY_API", base)
        monkeypatch.setattr(public, "RELEASES", f"{base}/releases/")
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            receipt_digest = public.digest(out / "assets/release.json")
            public.verify_public(out, version, receipt_digest)
            assert len(seen) == len(bodies) and set(seen) == {(path, None) for path in bodies}
            android_feed = "/releases/latest/download/android-update.json"
            bodies[android_feed] = bytes(len(bodies[android_feed]))
            with pytest.raises(ValueError, match="Public artifact does not match"):
                public.verify_public(out, version, receipt_digest)
            bodies[android_feed] = files["android-update.json"]
            (out / "assets" / public.names(version)[3]).write_bytes(b"changed APK")
            with pytest.raises(ValueError, match="Local artifact changed"):
                public.verify_public(out, version, receipt_digest)
            bodies[f"/commits/v{version}"] = json.dumps({"sha": "b" * 40}).encode()
            with pytest.raises(ValueError, match="approved source commit"):
                public.verify_public(out, version, receipt_digest)
            with pytest.raises(ValueError, match="approved SHA-256"):
                public.verify_public(out, version, "c" * 64)
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("mode", ["optional", "configured", "missing-publisher", "missing-config"])
def test_prepare_passes_only_complete_authenticode_settings_to_the_desktop_builder(tmp_path, monkeypatch, mode):
    key = tmp_path / "key"
    key.touch()
    monkeypatch.setenv("TAURI_SIGNING_PRIVATE_KEY", str(key))
    config = tmp_path / "signing.json"
    public.write_json(config, {"certificateThumbprint": "a" * 40, "digestAlgorithm": "sha256",
                               "timestampUrl": "https://timestamp.example", "tsp": True})
    args = Namespace(version="0.1.18", revision="a" * 40, updater_public_key=key,
                     windows_signing=config if mode in {"configured", "missing-publisher"} else None,
                     publisher="Publisher" if mode in {"configured", "missing-config"} else None,
                     windows_test_feed=None, android_test_feed=None)
    monkeypatch.setattr(desktop, "revision_of", lambda revision: revision)
    monkeypatch.setattr(desktop, "public_key", lambda _: "update public key")
    commands = []
    monkeypatch.setattr(desktop, "run", commands.append)
    receipts = []
    monkeypatch.setattr(public, "write_candidate", lambda *values: receipts.append(values))
    out = tmp_path / "candidate"
    if mode.startswith("missing"):
        with pytest.raises(ValueError, match="Supply --windows-signing and --publisher together"):
            public.prepare(out, args)
        assert not commands and not out.exists()
        return
    public.prepare(out, args)
    windows, android = commands
    assert "tool/build_desktop.py" in windows and "tool/build_android.ps1" in android
    assert windows[windows.index("--update-feed") + 1] == desktop.DEFAULT_UPDATE_FEED
    assert "--revision" in windows and "--updater-public-key" in windows
    if mode == "configured":
        assert windows[-4:] == ["--windows-signing", config, "--publisher", "Publisher"]
    else:
        assert "--windows-signing" not in windows and "--publisher" not in windows
    assert receipts[0][-4:] == (args.publisher, True, desktop.DEFAULT_UPDATE_FEED, "update public key")


@pytest.mark.parametrize("form", ["valid", "other-key", "installer", "signature", "comment", "missing-global", "version", "two-versions"])
def test_updater_signature_requires_authentic_installer_and_unambiguous_version(tmp_path, form):
    key = Ed25519PrivateKey.generate()
    verifier = Ed25519PrivateKey.generate() if form == "other-key" else key
    content = b"installer bytes"
    comment = b"timestamp:0\tfile:setup.exe\tversion:0.1.18"
    if form == "two-versions":
        comment += b"\tversion:0.1.17"
    lines = sign(key, content, comment)
    if form == "signature":
        lines[1] = base64.b64encode(b"ED" + KEY_ID + bytes(64))
    elif form == "comment":
        lines[2] += b"\tnote:edited"
    elif form == "missing-global":
        lines.pop()
    installer, signature = tmp_path / "setup.exe", tmp_path / "setup.exe.sig"
    installer.write_bytes(content if form != "installer" else b"changed installer")
    value = base64.b64encode(b"\n".join(lines)).decode()
    signature.write_text(value, encoding="utf-8")
    version = "0.1.17" if form == "version" else "0.1.18"
    if form == "valid":
        assert desktop.updater_signature(installer, signature, public_key(verifier), version) == value
    else:
        hint = "release version" if form in {"version", "two-versions"} else "verify the installer"
        with pytest.raises(ValueError, match=hint):
            desktop.updater_signature(installer, signature, public_key(verifier), version)
