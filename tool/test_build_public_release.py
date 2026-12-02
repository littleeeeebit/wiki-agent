import base64
import json
from argparse import Namespace

import pytest

import build_desktop as desktop
import build_public_release as public


@pytest.fixture
def candidate(tmp_path):
    version = "0.1.18"
    out, windows = tmp_path / "out", tmp_path / "windows"
    (out / "android").mkdir(parents=True)
    windows.mkdir()
    exe, signature, latest, apk, _ = public.names(version)
    (out / "android" / apk).write_bytes(b"signed APK fixture")
    for name in (exe, "wiki-agent.exe", signature):
        (windows / name).write_bytes(name.encode())
    public.write_json(windows / latest, {"version": version, "notes": "Release notes",
        "platforms": {"windows-x86_64": {"url": desktop.update_asset_url(desktop.DEFAULT_UPDATE_FEED, version, exe),
                                       "signature": signature}}})
    return version, out, windows


@pytest.mark.parametrize("publisher", [None, "Publisher"])
def test_candidate_contains_only_versioned_assets_and_anonymous_reads_verify_every_digest(candidate, monkeypatch, publisher):
    version, out, windows = candidate
    public.write_candidate(out, windows, version, 1018, "a" * 40, publisher, True, desktop.DEFAULT_UPDATE_FEED)
    assets = out / "assets"
    receipt_digest = public.digest(assets / "release.json")
    assert set(p.name for p in assets.iterdir()) == {*public.names(version), "release.json"}
    receipt = json.loads((assets / "release.json").read_text(encoding="utf-8"))
    assert receipt["revision"] == "a" * 40
    assert receipt["windowsPublisher"] == publisher
    notes = (out / "release-notes.md").read_text(encoding="utf-8")
    assert ("may warn or block installation" in notes) == (publisher is None)
    apk = assets / f"wiki-agent-{version}.apk"
    phone = json.loads((assets / "android-update.json").read_text(encoding="utf-8"))
    assert (phone["version"], phone["versionCode"], phone["size"], phone["sha256"]) == (version, 1018, apk.stat().st_size, public.digest(apk))
    seen = []

    def receive(url, size):
        seen.append(url)
        saved = assets / url.rsplit("/", 1)[-1]
        assert saved.stat().st_size == size
        return public.digest(saved)

    monkeypatch.setattr(public, "anonymous_digest", receive)
    monkeypatch.setattr(public, "anonymous_revision", lambda _: "a" * 40)
    public.verify_public(out, version, receipt_digest)
    assert {url for url in seen if "/latest/" in url} == {
        public.RELEASES + "latest/download/latest.json", public.RELEASES + "latest/download/android-update.json"}
    apk.write_bytes(b"swapped APK")
    with pytest.raises(ValueError, match="Local artifact changed"):
        public.verify_public(out, version, receipt_digest)
    monkeypatch.setattr(public, "anonymous_revision", lambda _: "b" * 40)
    with pytest.raises(ValueError, match="approved source commit"):
        public.verify_public(out, version, receipt_digest)
    with pytest.raises(ValueError, match="approved SHA-256"):
        public.verify_public(out, version, "c" * 64)


def test_assembly_never_exposes_a_candidate_with_mismatched_windows_metadata(candidate):
    version, out, windows = candidate
    (windows / public.names(version)[1]).write_text("another signature", encoding="utf-8")
    with pytest.raises(ValueError, match="metadata must match"):
        public.write_candidate(out, windows, version, 1018, "a" * 40, "Publisher", True, desktop.DEFAULT_UPDATE_FEED)
    assert not (out / "assets").exists()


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
    assert receipts[0][-3:] == (args.publisher, True, desktop.DEFAULT_UPDATE_FEED)


def test_updater_signature_requires_configured_key_and_release_version(tmp_path):
    key_id = b"key-id00"
    key = base64.b64encode(b"untrusted comment: minisign public key:\n" + base64.b64encode(b"Ed" + key_id + bytes(32)))
    body = b"untrusted comment: signature\n" + base64.b64encode(b"ED" + key_id + bytes(64))
    path = tmp_path / "signature"
    value = base64.b64encode(body + b"\ntrusted comment: timestamp:0\tfile:setup.exe\tversion:0.1.18\n")
    path.write_bytes(value)
    assert desktop.updater_signature(path, key, "0.1.18") == value.decode()
    with pytest.raises(ValueError, match="artifact's release version"):
        desktop.updater_signature(path, key, "0.1.17")
    wrong_key = base64.b64encode(b"comment\n" + base64.b64encode(b"Ed" + b"otherkey" + bytes(32)))
    with pytest.raises(ValueError, match="configured update key"):
        desktop.updater_signature(path, wrong_key, "0.1.18")
