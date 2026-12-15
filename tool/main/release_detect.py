"""Read the same release inputs from a checkout or a pinned Git tree without running project code."""

import json
import os
import posixpath
import re
import tomllib
from pathlib import Path, PureWindowsPath

from common import is_junction

from . import release

CONF = "src-tauri/tauri.conf.json"
CARGO = "src-tauri/Cargo.toml"
GRADLE = ("src-tauri/gen/android/app/build.gradle.kts", "src-tauri/gen/android/app/build.gradle")
SCRIPT = "scripts/package-release.ps1"
BUILD = "src-tauri/build.rs"
UPDATES = "src-tauri/src/updates.rs"
ADAPTER = ".wiki/adapter.toml"
FILES = (CONF, CARGO, "package.json", *GRADLE, SCRIPT, BUILD, UPDATES, ADAPTER)
NEEDS_SETUP = ("unconfigured_detectable", "partial_drift")


def _notes_contract(text):
    hints = {}
    marker = re.search(r"""["'](<!--[^\r\n]*?-->)["']""", text)
    if marker and re.search(r"## Features|approved|marker|\b(?:contains|lines)\s*\(", text, re.I):
        hints["notes_marker"] = marker[1]
    if "## Features" in text:
        limit = re.search(r"\b(?:max_?features|features_?max)\w*\s*(?::\s*\w+)?\s*=\s*([1-9]\d*)\b", text, re.I)
        if not limit:
            limit = re.search(r"(?:count\(\)|\.length)\s*(?:<=|>|-le|-gt)\s*([1-9]\d*)\b", text, re.I)
        if limit:
            hints["features_max_chars"] = int(limit[1])
    return hints


def _package_script(text):
    script = re.sub(r"(?m)^\s*#.*$", "", text)
    # Normalize PowerShell environment reads before comparing either side of a guard.
    for pattern in (r"\$\{env:(\w+)\}",
                    r"""\[(?:System\.)?Environment\]::GetEnvironmentVariable\(\s*['"](\w+)['"]\s*\)""",
                    r"\bGet-(?:Item|ChildItem|Content)\s+Env:(\w+)"):
        script = re.sub(pattern, r"$env:\1", script, flags=re.I)
    return script


def _version_guard(script):
    source = r"\$(?:(?:package|pkg|config|cargo|tauri|source|committed)\.?)?version\b"
    injected = r"\$env:RELEASE_VERSION\b"
    for left, right in ((source, injected), (injected, source)):
        if re.search(rf"{left}\s*-c?ne\s*{right}|-not\s*\(\s*{left}\s*-c?eq\s*{right}\s*\)", script, re.I):
            return True
    return False


def _local(repo, path):
    node = repo
    for part in path.relative_to(repo).parts:
        node = node / part
        if node.is_symlink() or is_junction(node):
            return False
    return path.resolve().is_relative_to(repo.resolve())


def _local_rust(repo, root):
    if not _local(repo, root):
        return
    for folder, dirs, files in os.walk(root):
        base = Path(folder)
        dirs[:] = [d for d in dirs if d != "tests" and _local(repo, base / d)]
        for file in files:
            name = (base / file).relative_to(repo).as_posix()
            if file.endswith(".rs") and _regular(repo, None, name):
                yield name


def _rust_files(repo, sha):
    root = "src-tauri/src"
    if sha:
        rows = release.git(repo, "ls-tree", "-r", "-z", sha, "--", root).split("\0")
        files = {row.split("\t", 1)[1] for row in rows if row.startswith(("100644 ", "100755 "))}
        # Avoid launching git show for every unrelated Rust module in a large tree.
        if files:
            hits = release.ran(["git", "grep", "-l", "-z", "--no-textconv", "-F", "-e", "CARGO_PKG_VERSION",
                                "-e", "<!--", "-e", "## Features", sha, "--", root], 120, cwd=repo)
            if hits.returncode in (0, 1):
                files.intersection_update(line.partition(":")[2] for line in hits.stdout.split("\0"))
    else:
        files = _local_rust(repo, repo / root)
    return sorted(f for f in files if f.endswith(".rs") and not f.endswith(("_tests.rs", "_test.rs"))
                  and "/tests/" not in f)


def _production(text):
    """Skip debug/test statements and balanced items, ignoring braces in strings and comments."""
    cfg = re.compile(r"#\s*\[\s*cfg\s*\(\s*(?:test|debug_assertions)\s*\)\s*\]")
    tokens = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/|[{};]', re.S)
    parts, start = [], 0
    while match := cfg.search(text, start):
        parts.append(text[start:match.start()])
        depth = 0
        for token in tokens.finditer(text, match.end()):
            value = token[0]
            if value == "{":
                depth += 1
            elif value == "}":
                depth -= 1
            if depth == 0 and value in ("}", ";"):
                start = token.end()
                break
        else:
            start = match.end()
            break
    return "".join(parts) + text[start:]


def _runtime_drift(name, text, build):
    if not name.endswith("/updates.rs") and not re.search(r"installed_version|releases", text):
        return False
    cargo = r'\benv!\s*\(\s*"CARGO_PKG_VERSION"\s*\)'
    if not re.search(cargo, text):
        return False
    production = _production(text)
    if re.search(r'option_env!\s*\(\s*"RELEASE_VERSION"\s*\)', production):
        return False
    return "RELEASE_VERSION" not in build or "rustc-env=" not in build or bool(re.search(cargo, production))


def _package_drift(read, package, draft, rust, strict):
    wrong = []
    contract = package.get("contract")
    if type(contract) is not int or contract != release.PACKAGE_CONTRACT:
        wrong.append("package.contract")
    elif not strict:
        return wrong
    script = _package_script(read(SCRIPT))
    variables = set(re.findall(r"\$ENV:(\w+)", script.upper()))
    if not {"RELEASE_VERSION", "RELEASE_TAURI_CONFIG"} <= variables or _version_guard(script):
        wrong.append("package.dynamic_version")
    if "RELEASE_NOTES_FILE" not in variables:
        wrong.append("package.notes_file")
    build = re.sub(r"(?m)^\s*//.*$", "", read(BUILD))
    hints = _notes_contract(script)
    for name, text in rust:
        text = re.sub(r"(?m)^\s*//.*$", "", text)
        if "package.runtime_version" not in wrong and _runtime_drift(name, text, build):
            wrong.append("package.runtime_version")
        hints.update(_notes_contract(text))
    draft.update(hints)
    if any(package.get(k) != v for k, v in hints.items()):
        wrong.append("package.notes_contract")
    return wrong


def _managed_drift(result, cfg, kinds, bundle):
    result["missing_kinds"] = [k for k in kinds if not isinstance(cfg.get(k), dict)]
    draft = result["draft"]
    for kind, fields in (("android", ["application_id"]), ("desktop", ["product_name", "publisher"])):
        if kind not in kinds or not isinstance(cfg.get(kind), dict):
            continue
        for field in fields:
            if field == "publisher" and not bundle.get("publisher"):
                continue  # An inferred publisher is only a hint until the EXE is read.
            if draft[field] and draft[field] != cfg[kind].get(field):
                result["mismatches"].append(f"{kind}.{field}")


def _regular(repo, sha, name):
    file = PureWindowsPath(name)
    if not file.name or file.anchor or ".." in file.parts or ":" in name:
        return False
    name = file.as_posix()
    if sha:
        row = release.git(repo, "ls-tree", sha, "--", ":(literal)" + name)
        return row.startswith(("100644 ", "100755 "))
    local = repo / name
    return _local(repo, local) and local.is_file()


def detect(repo: Path, sha: str | None = None, *, strict_package: bool = False) -> dict:
    if sha:
        rows = release.git(repo, "ls-tree", "-r", "-z", sha, "--", *FILES).split("\0")
        names = {row.split("\t", 1)[1] for row in rows if row.startswith(("100644 ", "100755 "))}
    else:
        names = {f for f in FILES if _regular(repo, None, f)}

    def read(name):
        if name not in names:
            return ""
        try:
            return release.git(repo, "show", f"{sha}:{name}") if sha else (repo / name).read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return ""

    def rust():
        for name in _rust_files(repo, sha):
            names.add(name)
            yield name, read(name)

    def table(name):
        try:
            value = (tomllib.loads if name.endswith(".toml") else json.loads)(read(name))
            return value if isinstance(value, dict) else {}
        except ValueError:
            return {}

    conf = table(CONF)
    bundle = conf.get("bundle")
    bundle = bundle if isinstance(bundle, dict) else {}
    targets = bundle.get("targets", "all")
    targets = targets if isinstance(targets, list) else [targets]
    gradle = next((g for g in GRADLE if g in names), "")
    kinds = []
    if gradle and CONF in names:
        kinds.append("android")
    if CONF in names and CARGO in names and bundle.get("active", True) and any(
            t in ("all", "nsis") for t in targets):
        kinds.append("desktop")
    mode = "package" if SCRIPT in names else "managed" if kinds else None
    if mode == "package":
        kinds = ["android", "desktop"]
    result = {"mode": mode, "kinds": kinds, "missing_kinds": [], "mismatches": [], "draft": {}}
    if not mode:
        return dict(result, status="not_applicable", summary="이 프로젝트에서는 설치 파일 배포 대상이 감지되지 않았습니다.")

    adapter = table(ADAPTER)
    cfg = adapter.get("release") if isinstance(adapter.get("release"), dict) else {}
    current = cfg.get("version_source")
    sources = [CONF, CARGO, "package.json"]
    version = conf.get("version")
    if isinstance(version, str) and version.endswith(".json"):
        reference = posixpath.normpath(posixpath.join(posixpath.dirname(CONF), version.replace("\\", "/")))
        sources = [reference, "package.json", CARGO]
    if isinstance(current, str) and current.endswith((".json", ".toml")):
        sources.append(current)
    versions = {}
    for name in dict.fromkeys(sources):
        if name not in FILES:
            if not _regular(repo, sha, name):
                continue
            names.add(name)
        data = conf if name == CONF else table(name)
        if name.endswith(".toml") and isinstance(data.get("package"), dict):
            data = data["package"]
        version = data.get("version") if isinstance(data, dict) else None
        if isinstance(version, str) and release.SEMVER.fullmatch(version):
            versions[name] = version
    source = next(iter(versions), CONF if conf else "package.json")
    identifier = str(conf.get("identifier") or "")
    app = re.search(r"""(?m)^\s*applicationId\s*(?:=\s*)?["']([\w.]+)["']""", read(gradle))
    parts = identifier.split(".")
    draft = result["draft"]
    if mode == "package":
        draft["contract"] = release.PACKAGE_CONTRACT
    draft.update(version_source=source, identifier=identifier, application_id=app[1] if app else "",
                 product_name=conf.get("productName"), publisher=bundle.get("publisher") or (parts[1] if len(parts) > 1 else ""))
    summary = "프로젝트 패키저 감지됨" if mode == "package" else " · ".join(
        {"android": "Android APK", "desktop": "Windows 설치 파일"}[k] for k in kinds) + " (Tauri 감지됨)"
    if "release" not in adapter:
        return dict(result, status="unconfigured_detectable", summary=summary)
    wrong = result["mismatches"]
    if ("package" in cfg) != (mode == "package"):
        wrong.append("mode")
    if mode == "managed":
        _managed_drift(result, cfg, kinds, bundle)
    elif isinstance(cfg.get("package"), dict):
        wrong.extend(_package_drift(read, cfg["package"], draft, rust(), strict_package))
    if not isinstance(current, str) or current not in versions or (
            mode == "managed" and versions[current] != versions[source]):
        wrong.append("version_source")
    if not wrong and not result["missing_kinds"]:
        try:
            checked = release.checked_settings(cfg)
            template = checked.get("package", {}).get("notes_template")
            if template and not _regular(repo, sha, template):
                wrong.append("package.notes_template 경로")
        except ValueError as exc:
            wrong.append(str(exc))
    issues = [*result["missing_kinds"], *wrong]
    return dict(result, status="partial_drift" if issues else "configured",
                summary=summary + (" — " + ", ".join(issues) if issues else ""))


def notes(path):
    try:
        info = detect(path)
    except (OSError, UnicodeError):
        return ["배포 설정 파일을 읽지 못했습니다."]
    if info["status"] in NEEDS_SETUP:
        label = "배포 설정 동기화 필요" if info["status"] == "partial_drift" else "배포 설정 필요"
        return [label + " — " + info["summary"]]
    return []
