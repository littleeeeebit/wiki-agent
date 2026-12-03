"""Prepare wiki-agent's signed release assets or verify the published bytes anonymously."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

import build_desktop as desktop
from main import release
from verify import Pending, locked

RELEASES = f"https://github.com/{desktop.REPOSITORY}/releases/"
REPOSITORY_API = f"https://api.github.com/repos/{desktop.REPOSITORY}"
# AndroidUpdate applies this limit to the whole serialized feed body.
MAX_ANDROID_FEED_BYTES = 64 * 1024
MAX_APK = 160 * 1024 * 1024


def write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def names(version: str) -> tuple[str, ...]:
    installer = f"wiki-agent_{version}_x64-setup.exe"
    return installer, f"{installer}.sig", "latest.json", f"wiki-agent-{version}.apk", "android-update.json"


def check_android_feed(path: Path) -> None:
    if path.stat().st_size > MAX_ANDROID_FEED_BYTES:
        raise ValueError(f"Android update feed exceeds the phone's {MAX_ANDROID_FEED_BYTES:,}-byte limit. Shorten the release notes.")


def write_candidate(out: Path, windows: Path, version: str, code: int, revision: str,
                    publisher: str | None, production: bool, feed: str, updater_key: str) -> None:
    installer, signature, latest, apk, android_feed = names(version)
    manifest = json.loads((windows / latest).read_text(encoding="utf-8"))
    payload = manifest["platforms"]["windows-x86_64"]
    if (manifest["version"] != version or payload["url"] != desktop.update_asset_url(feed, version, installer)
            or payload["signature"] != (windows / signature).read_text(encoding="utf-8").strip()):
        raise ValueError("Windows update metadata must match the prepared version, installer and signature")
    android = out / "android" / apk
    size = android.stat().st_size
    if not 0 < size <= MAX_APK:
        raise ValueError("APK exceeds the phone updater's download limit or is empty")
    # A failed build leaves staging for diagnosis. Only a complete set gets the assets name.
    stage = out / "staging"
    stage.mkdir()
    for name in (installer, signature, latest):
        shutil.copyfile(windows / name, stage / name)
    if payload["signature"] != desktop.updater_signature(stage / installer, stage / signature, updater_key, version):
        raise ValueError("Staged Windows update signature changed during preparation")
    shutil.copyfile(android, stage / apk)
    write_json(stage / android_feed, {"version": version, "versionCode": code, "size": size,
                                     "sha256": digest(stage / apk), "notes": manifest["notes"]})
    check_android_feed(stage / android_feed)
    write_json(stage / "release.json", {"version": version, "revision": revision, "production": production,
        "windowsPublisher": publisher, "windowsExeSha256": digest(windows / "wiki-agent.exe"),
        "androidVersionCode": code, "androidSignerSha256": (desktop.ROOT / "android/release-signing.sha256").read_text(encoding="utf-8").strip(),
        "sha256": {name: digest(stage / name) for name in names(version)}})
    notes = manifest["notes"]
    if publisher is None:
        notes += ("\n\nThe Windows installer does not have an Authenticode publisher signature. "
                  "Windows or your organization's security policy may warn or block installation. "
                  "Check the installer SHA-256 in `release.json`. The app verifies in-app updates with its Tauri update key.")
    (out / "release-notes.md").write_text(notes + "\n", encoding="utf-8")
    stage.rename(out / "assets")


def prepare(out: Path, args) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", args.revision):
        raise ValueError("Supply a full, lowercase source commit SHA")
    desktop.revision_of(args.revision)
    updater_key = desktop.public_key(args.updater_public_key)
    desktop.signing_config(args.windows_signing, args.publisher)
    if not Path(os.environ.get("TAURI_SIGNING_PRIVATE_KEY", "")).is_file():
        raise ValueError("Set TAURI_SIGNING_PRIVATE_KEY to the protected desktop update key file")
    if bool(args.windows_test_feed) != bool(args.android_test_feed):
        raise ValueError("Provide both isolated HTTPS feeds or neither")
    production = not args.windows_test_feed
    desktop.release_history(args.version, include_rehearsals=not production)
    feed = args.windows_test_feed or desktop.DEFAULT_UPDATE_FEED
    if not production and (urlsplit(feed).hostname == "github.com"
                           or urlsplit(args.android_test_feed).hostname == "github.com"
                           or not urlsplit(feed).path.endswith("/latest.json")
                           or not urlsplit(args.android_test_feed).path.endswith("/android-update.json")):
        raise ValueError("Isolated feeds need latest.json and android-update.json on a separate HTTPS host")
    code = release.code(args.version)
    if code <= 6:
        raise ValueError("Android versionCode must advance beyond the existing signed app")
    with locked(out.parent / "build.lock"):
        out.mkdir(exist_ok=False)
        windows_cmd = [sys.executable, "tool/build_desktop.py", "--version", args.version, "--revision", args.revision,
                       "--updater-public-key", args.updater_public_key, "--update-feed", feed]
        if args.windows_signing is not None:
            windows_cmd.extend(["--windows-signing", args.windows_signing, "--publisher", args.publisher])
        desktop.run(windows_cmd)
        cmd = ["pwsh", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", "tool/build_android.ps1",
               "-ReleaseVersion", args.version, "-VersionCode", code, "-OutputDirectory", out / "android"]
        if not production:
            cmd.extend(["-UpdateFeed", args.android_test_feed])
        desktop.run(cmd)
        desktop.revision_of(args.revision)
        windows = desktop.ROOT / "raw/desktop/releases" / args.version
        write_candidate(out, windows, args.version, code, args.revision, args.publisher, production, feed, updater_key)
    print(f"Signed release candidate prepared at {out / 'assets'}")


class PublicRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        if (url.scheme != "https" or url.hostname not in {"github.com", "release-assets.githubusercontent.com",
                                                         "objects.githubusercontent.com"}
                or url.username is not None or url.port not in (None, 443)):
            raise ValueError("Public release download redirected outside GitHub HTTPS")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def anonymous_digest(url: str, size: int) -> str:
    checksum = hashlib.sha256()
    with build_opener(PublicRedirects()).open(url, timeout=45) as response:
        while chunk := response.read(min(size + 1, 1024 * 1024)):
            size -= len(chunk)
            if size < 0:
                raise ValueError(f"Unexpected length at {url}")
            checksum.update(chunk)
        if size:
            raise ValueError(f"Incomplete download at {url}")
    return checksum.hexdigest()


def anonymous_api(path: str) -> dict | list:
    with build_opener(PublicRedirects()).open(REPOSITORY_API + path, timeout=45) as response:
        return json.loads(response.read(2 * 1024 * 1024))


def anonymous_revision(version: str) -> str:
    return anonymous_api(f"/commits/v{version}")["sha"]


def public_inventory(version: str, expected: set[str]) -> None:
    release = anonymous_api(f"/releases/tags/v{version}")
    if (not isinstance(release, dict) or release.get("tag_name") != f"v{version}" or release.get("draft") is not False
            or release.get("prerelease") is not False or type(release.get("id")) is not int or release["id"] <= 0):
        raise ValueError("Expected a public stable release for the approved tag")
    # A page fits all six approved files. Any additional asset makes this page fail.
    assets = anonymous_api(f"/releases/{release['id']}/assets?per_page=100")
    if (not isinstance(assets, list) or len(assets) != len(expected)
            or any(not isinstance(asset, dict) or asset.get("state") != "uploaded"
                   or not isinstance(asset.get("name"), str) for asset in assets)
            or {asset["name"] for asset in assets} != expected):
        raise ValueError("Public release asset inventory does not match the approved filenames")


def verify_public(out: Path, version: str, approved_receipt: str) -> None:
    assets = out / "assets"
    receipt_bytes = (assets / "release.json").read_bytes()
    if hashlib.sha256(receipt_bytes).hexdigest() != approved_receipt:
        raise ValueError("The local release receipt does not match the approved SHA-256")
    receipt = json.loads(receipt_bytes)
    if receipt["version"] != version or receipt["production"] is not True or set(receipt["sha256"]) != set(names(version)):
        raise ValueError("Use the complete local production candidate for this public verification")
    check_android_feed(assets / "android-update.json")
    if anonymous_revision(version) != receipt["revision"]:
        raise ValueError(f"Public tag v{version} does not resolve to the approved source commit")
    public_inventory(version, {*names(version), "release.json"})
    for name in (*names(version), "release.json"):
        saved = assets / name
        checksum = approved_receipt if name == "release.json" else digest(saved)
        if name != "release.json" and checksum != receipt["sha256"][name]:
            raise ValueError(f"Local artifact changed after preparation: {name}")
        urls = [f"{RELEASES}download/v{version}/{name}"]
        if name in ("latest.json", "android-update.json"):
            urls.append(f"{RELEASES}latest/download/{name}")
        for url in urls:
            if anonymous_digest(url, saved.stat().st_size) != checksum:
                raise ValueError(f"Public artifact does not match the approved candidate: {url}")
    print(f"Anonymous downloads and both latest update feeds match the v{version} candidate")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("prepare")
    build.add_argument("--version", required=True)
    build.add_argument("--revision", required=True)
    build.add_argument("--windows-signing", type=Path, help="Optional Authenticode configuration, paired with --publisher")
    build.add_argument("--publisher", help="Expected Windows certificate display name")
    build.add_argument("--updater-public-key", type=Path, required=True)
    build.add_argument("--windows-test-feed", type=desktop.https_feed)
    build.add_argument("--android-test-feed", type=desktop.https_feed)
    public = commands.add_parser("verify-public")
    public.add_argument("--version", required=True)
    public.add_argument("--receipt-sha256", required=True)
    args = parser.parse_args()
    if not release.SEMVER.fullmatch(args.version):
        parser.error("Use a numeric MAJOR.MINOR.PATCH version")
    try:
        out = desktop.ROOT / "raw/public-releases" / args.version
        if args.command == "prepare":
            out.parent.mkdir(parents=True, exist_ok=True)
            prepare(out, args)
        else:
            verify_public(out, args.version, args.receipt_sha256.lower())
    except (OSError, ValueError, KeyError, Pending, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Release {args.command} failed: {error}\n")


if __name__ == "__main__":
    main()
