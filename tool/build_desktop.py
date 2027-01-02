"""Build a Windows NSIS installer from an allow-listed, self-contained payload."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.request import urlopen
from urllib.parse import quote, urljoin, urlsplit
import zipfile

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

import eval_inputs
from agent import build_antigravity_guard, cli_command
from decision import MODELS

ROOT = Path(__file__).resolve().parents[1]
PYTHON_VERSION = "3.14.10"
# Python.org's release Sigstore bundle, messageSignature.messageDigest.
PYTHON_SHA256 = base64.b64decode("kJBeZKhAVX2MG8T1t02z1+6F4/+yF2EcrBx4E6zqQVk=").hex()
REPOSITORY = "littleeeeebit/wiki-agent"
DEFAULT_UPDATE_FEED = f"https://github.com/{REPOSITORY}/releases/latest/download/latest.json"
FOLDERS = ("tool", "operator", "craft", "skills", "docs", "adapters")
FILES = ("SCHEMA.md", "ENFORCEMENT.md", "MAINTENANCE.md", "README.md", "index.md", "DESIGN.md",
         "requirements-hooks.txt", "requirements-chat.txt")


def run(argv, *, cwd: Path | None = None, **kwargs):
    subprocess.run(list(map(str, argv)), cwd=ROOT if cwd is None else cwd, check=True, **kwargs)


def release_history(version: str, *, include_rehearsals: bool = True) -> list[dict]:
    rows = json.loads((ROOT / "docs/windows-releases.json").read_text(encoding="utf-8"))
    def number(value):
        return tuple(map(int, value.split(".")))
    if not isinstance(rows, list) or not rows or any(
        not isinstance(row, dict) or not re.fullmatch(r"\d+\.\d+\.\d+", row.get("version", ""))
        or not isinstance(row.get("notes"), str) or not row["notes"].strip() for row in rows
    ) or len({row["version"] for row in rows}) != len(rows):
        raise ValueError("Release history needs unique numeric versions and nonempty notes")
    selected = sorted((row for row in rows if number(row["version"]) <= number(version)
                       and (include_rehearsals or not row.get("rehearsal"))), key=lambda row: number(row["version"]), reverse=True)
    if not selected or selected[0]["version"] != version:
        raise ValueError(f"Add release notes for {version} to docs/windows-releases.json before building")
    return selected


def https_feed(value: str) -> str:
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.query or parsed.fragment
                or any(c.isspace() for c in value) or parsed.port is not None and not 1 <= parsed.port <= 65535):
            raise ValueError
    except ValueError:
        raise argparse.ArgumentTypeError("Use an HTTPS feed without credentials, query parameters or fragments") from None
    return value


def update_asset_url(feed: str, version: str, filename: str) -> str:
    if feed == DEFAULT_UPDATE_FEED:
        return f"https://github.com/{REPOSITORY}/releases/download/v{version}/{quote(filename)}"
    return urljoin(feed, quote(filename))


def public_key(path: Path) -> str:
    value = path.read_text(encoding="utf-8").strip()
    decoded = base64.b64decode(value, validate=True)
    if not decoded.startswith(b"untrusted comment: minisign public key:"):
        raise ValueError("The updater public-key input must be the generated .pub file, never a private key")
    return value


def revision_of(expected: str | None = None, *, allow_dirty: bool = False) -> str:
    dirty = subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT).strip()
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if dirty and not allow_dirty:
        raise ValueError("Commit source changes before building a publishable installer")
    if expected is not None and revision != expected:
        raise ValueError(f"Check out the exact release commit {expected}; HEAD is {revision}")
    return revision


def signing_config(path: Path | None, publisher: str | None) -> dict:
    if path is None and publisher is None:
        return {}
    if path is None or not publisher or not publisher.strip():
        raise ValueError("Supply --windows-signing and --publisher together")
    config = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("Supply a Windows signing configuration and the expected publisher name")
    if set(config) == {"signCommand"}:
        command = config["signCommand"]
        if (isinstance(command, dict) and set(command) == {"cmd", "args"}
                and isinstance(command["cmd"], str) and Path(command["cmd"]).is_file()
                and Path(command["cmd"]).is_absolute() and isinstance(command["args"], list)
                and all(isinstance(arg, str) for arg in command["args"]) and command["args"].count("%1") == 1):
            return config
    if (set(config) == {"certificateThumbprint", "digestAlgorithm", "timestampUrl", "tsp"}
            and isinstance(config["certificateThumbprint"], str)
            and re.fullmatch(r"[0-9a-fA-F]{40}", config["certificateThumbprint"])
            and config["digestAlgorithm"] == "sha256" and config["tsp"] is True
            and isinstance(config["timestampUrl"], str)):
        https_feed(config["timestampUrl"])
        return config
    raise ValueError("Use a certificate thumbprint with SHA-256 and HTTPS timestamping, or a Tauri signCommand with %1")


def verify_publisher(file: Path, publisher: str, thumbprint: str = "") -> None:
    # Use a literal path and check the embedded signature of the final bytes.
    script = """
    $ErrorActionPreference = 'Stop'
    $s = Get-AuthenticodeSignature -LiteralPath $env:WIKI_VERIFY_PE
    if ($s.Status -ne 'Valid' -or $s.SignatureType -ne 'Authenticode' -or !$s.TimeStamperCertificate) { exit 1 }
    $c = $s.SignerCertificate
    if ($c.Subject -eq $c.Issuer -or $c.GetNameInfo('SimpleName', $false) -cne $env:WIKI_VERIFY_PUBLISHER) { exit 2 }
    if ($env:WIKI_VERIFY_THUMBPRINT -and $c.Thumbprint -ne $env:WIKI_VERIFY_THUMBPRINT) { exit 3 }
    """
    try:
        run(["pwsh", "-NoProfile", "-NonInteractive", "-Command", script], timeout=45,
            env={**os.environ, "WIKI_VERIFY_PE": str(file), "WIKI_VERIFY_PUBLISHER": publisher,
                 "WIKI_VERIFY_THUMBPRINT": thumbprint})
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"Embedded Windows publisher signature, identity or timestamp failed for {file.name}") from exc


def updater_signature(installer: Path, signature: Path, key: str, version: str) -> str:
    value = signature.read_text(encoding="utf-8").strip()
    try:
        _, public_line = base64.b64decode(key, validate=True).decode("utf-8").replace("\r\n", "\n").removesuffix("\n").split("\n")
        _, signature_line, trusted, global_line = (
            base64.b64decode(value, validate=True).decode("utf-8").replace("\r\n", "\n").removesuffix("\n").split("\n")
        )
        public_data = base64.b64decode(public_line, validate=True)
        signed_data = base64.b64decode(signature_line, validate=True)
        if (len(public_data) != 42 or public_data[:2] != b"Ed" or len(signed_data) != 74
                or signed_data[:10] != b"ED" + public_data[2:10] or not trusted.startswith("trusted comment: ")):
            raise ValueError("Invalid Tauri signature format or key ID")
        verifier = Ed25519PublicKey.from_public_bytes(public_data[10:])
        comment = trusted.removeprefix("trusted comment: ")
        with installer.open("rb") as stream:
            verifier.verify(signed_data[10:], hashlib.file_digest(stream, "blake2b").digest())
        verifier.verify(base64.b64decode(global_line, validate=True), signed_data[10:] + comment.encode("utf-8"))
    except (ValueError, InvalidSignature) as exc:
        raise ValueError("The Tauri signature must verify the installer and trusted comment with the configured update key") from exc
    if [field for field in comment.split("\t") if field.startswith("version:")] != [f"version:{version}"]:
        raise ValueError("The trusted Tauri signature must name the artifact's release version exactly once")
    return value


def stage(destination: Path, version: str, revision: str, screen: Path | None = None) -> Path:
    """Stage tracked resources and the six policies from the retained Git snapshot."""
    if destination.exists():
        raise ValueError(f"Build directory already exists: {destination}")
    app = destination / "app"
    policies = eval_inputs.blobs(ROOT, "installer")
    expected = {f"eval/jev/{prefix}{name}" for prefix in ("", *(f"{m}/" for m in MODELS))
                for name in ("policy.json", "relation-policy.json")}
    if policies.keys() != expected:
        raise ValueError("Incomplete or unexpected installer policies")
    app.mkdir(parents=True)
    eval_inputs.publish(app, policies)
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode("utf-8").split("\0")
    for name in tracked:
        path = Path(name)
        if not name or not (name in FILES or any(name.startswith(folder + "/") for folder in FOLDERS)):
            continue
        if (path.name.startswith(("test_", "conftest")) or "__pycache__" in path.parts
                or name.startswith("tool/eval/") or name in ("tool/eval-inputs.toml", "tool/eval_inputs.py")
                or (name.startswith("adapters/") and name != "adapters/example.toml")):
            continue
        source = ROOT / path
        if source.is_symlink() or not source.is_file():
            raise ValueError(f"Not an ordinary tracked file: {name}")
        target = app / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    shutil.copytree(screen or ROOT / "web/dist", app / "web/dist")
    (app / "release.json").write_text(json.dumps({"version": version, "revision": revision}) + "\n", encoding="utf-8")
    return app


def runtime(destination: Path, cache: Path) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / f"python-{PYTHON_VERSION}-embed-amd64.zip"
    if not archive.exists():
        with urlopen(f"https://www.python.org/ftp/python/{PYTHON_VERSION}/{archive.name}", timeout=60) as response:
            archive.write_bytes(response.read(32 * 1024 * 1024))
    if hashlib.sha256(archive.read_bytes()).hexdigest() != PYTHON_SHA256:
        raise ValueError(f"Python release checksum failed: {archive}")
    python = destination / "python"
    python.mkdir()
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(python)
    # Isolated search paths also apply when a host runs a hook outside this app.
    (python / "python314._pth").write_text("python314.zip\n.\nLib/site-packages\n../app/tool\nimport site\n", encoding="utf-8")
    (python / "sitecustomize.py").write_text(
        "import sys\nsys.dont_write_bytecode = True\n"
        "for stream in (sys.stdin, sys.stdout, sys.stderr):\n"
        "    if stream is not None:\n        stream.reconfigure(encoding='utf-8', errors='replace')\n", encoding="utf-8")
    run([sys.executable, "-m", "pip", "install", "--ignore-installed", "--no-warn-conflicts", "--only-binary=:all:", "--platform", "win_amd64",
         "--implementation", "cp", "--python-version", "3.14", "--abi", "cp314", "--no-compile",
         "--target", python / "Lib/site-packages", "-r", ROOT / "requirements-chat.txt"])
    # Import smoke check uses the bundled interpreter, not the builder's environment.
    run([python / "python.exe", "-c", "import fastapi,uvicorn,wsproto,yaml,markdown_it,langfuse,psutil,ssl,sqlite3; print('Bundled runtime imports passed')"])


def smoke_backend(payload: Path) -> None:
    scratch = payload.parent / "runtime-check"
    scratch.mkdir()
    env = {k: v for k, v in os.environ.items() if not any(
        marker in k.upper() for marker in ("API_KEY", "TOKEN", "SECRET", "PASSWORD", "LANGFUSE"))}
    env.update(WIKI_DATA_HOME=str(scratch), WIKI_USER_HOME=str(scratch), WIKI_SEARCH="off",
               JEV_ENV=str(scratch / "absent.env"), TRANSLATE_ENV=str(scratch / "absent.env"), WIKI_JEV_FALLBACK="off")
    run([payload / "python/python.exe", "-c", "import main.app; print('Bundled backend imports passed')"], env=env)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--updater-public-key", type=Path, required=True)
    parser.add_argument("--update-feed", type=https_feed, default=DEFAULT_UPDATE_FEED,
                        help="Build-time HTTPS feed for isolated acceptance; defaults to production GitHub releases")
    parser.add_argument("--allow-dirty", action="store_true", help="Development artifact only; never publish")
    parser.add_argument("--revision", help="Full source commit SHA required for public release production")
    parser.add_argument("--windows-signing", type=Path, help="Private build host JSON with Tauri Windows signing settings")
    parser.add_argument("--publisher", help="Expected Windows certificate display name")
    args = parser.parse_args()
    if os.name != "nt" or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", args.version):
        parser.error("Use Windows x64 and a numeric MAJOR.MINOR.PATCH version")
    if args.update_feed == DEFAULT_UPDATE_FEED and (args.allow_dirty or not args.revision):
        parser.error("Production needs clean source and --revision. Use an isolated feed for development.")
    try:
        windows_signing = signing_config(args.windows_signing, args.publisher)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if not os.environ.get("TAURI_SIGNING_PRIVATE_KEY"):
        parser.error("Set TAURI_SIGNING_PRIVATE_KEY to the ignored update key path (not a Windows signing certificate)")
    updater_key = public_key(args.updater_public_key)
    history = release_history(args.version, include_rehearsals=args.update_feed != DEFAULT_UPDATE_FEED)
    revision = revision_of(args.revision, allow_dirty=args.allow_dirty)
    out = ROOT / "raw/desktop/releases" / args.version
    if out.exists():
        parser.error(f"Version output already exists: {out}; use a new version")
    screen = out / "screen"
    run([*cli_command("npm"), "--prefix", "web", "run", "build", "--", "--outDir", screen, "--emptyOutDir"])
    payload = out / "payload"
    app = stage(payload, args.version, revision, screen)
    build_antigravity_guard(app / "tool/agy_native_guard.exe")
    runtime(payload, ROOT / "raw/desktop/downloads")
    smoke_backend(payload)
    # Run graph generation against the staged rules and no personal repositories.
    run([payload / "python/python.exe", app / "tool/graph.py", "--json", app / "graph.json"],
        env={**os.environ, "WIKI_ROOT": str(app)})
    inventory = {p.relative_to(payload).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in payload.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    (out / "payload-sha256.json").write_text(json.dumps(inventory, indent=2) + "\n", encoding="utf-8")
    config = out / "tauri.release.json"
    config.write_text(json.dumps({"version": args.version, "bundle": {
        "active": True, "targets": ["nsis"], "createUpdaterArtifacts": True,
        "resources": {str(payload) + "/": "payload/"},
        "windows": {**windows_signing, "allowDowngrades": False,
                    "nsis": {"installMode": "currentUser", "languages": ["English", "Korean"],
                              "displayLanguageSelector": True},
                    "webviewInstallMode": {"type": "embedBootstrapper"}}},
        "plugins": {"updater": {"pubkey": updater_key,
            "endpoints": [args.update_feed],
            "requireSignedVersion": True,
            "windows": {"installMode": "passive"}}}}, indent=2) + "\n", encoding="utf-8")
    run([*cli_command("npm"), "exec", "--", "tauri", "build", "--config", config], cwd=ROOT / "web",
        env={**os.environ, "WIKI_DESKTOP_BUNDLE": "1", "CARGO_TARGET_DIR": str(ROOT / "raw/desktop/target")})
    bundles = ROOT / "raw/desktop/target/release/bundle/nsis"
    installer = next(bundles.glob(f"*_{args.version}_x64-setup.exe"))
    signature = installer.with_suffix(".exe.sig")
    for file in (installer, signature):
        shutil.copyfile(file, out / file.name)
    shutil.copyfile(ROOT / "raw/desktop/target/release/wiki-agent.exe", out / "wiki-agent.exe")
    if windows_signing:
        for file in (out / "wiki-agent.exe", out / installer.name):
            verify_publisher(file, args.publisher, windows_signing.get("certificateThumbprint", ""))
    revision_of(revision, allow_dirty=args.allow_dirty)
    (out / "latest.json").write_text(json.dumps({"version": args.version, "notes": history[0]["notes"], "releases": history,
        "platforms": {"windows-x86_64": {"signature": updater_signature(out / installer.name, out / signature.name, updater_key, args.version),
            "url": update_asset_url(args.update_feed, args.version, installer.name)}}}, indent=2) + "\n", encoding="utf-8")
    print(f"Installer ready: {out / installer.name}")


if __name__ == "__main__":
    main()
