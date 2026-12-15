"""Read the same release inputs from a checkout or a pinned Git tree without running project code."""

import json
import posixpath
import re
import tomllib
from pathlib import Path, PureWindowsPath

from . import release

CONF = "src-tauri/tauri.conf.json"
CARGO = "src-tauri/Cargo.toml"
GRADLE = ("src-tauri/gen/android/app/build.gradle.kts", "src-tauri/gen/android/app/build.gradle")
SCRIPT = "scripts/package-release.ps1"
ADAPTER = ".wiki/adapter.toml"
FILES = (CONF, CARGO, "package.json", *GRADLE, SCRIPT, ADAPTER)
NEEDS_SETUP = ("unconfigured_detectable", "partial_drift")


def detect(repo: Path, sha: str | None = None) -> dict:
    if sha:
        rows = release.git(repo, "ls-tree", "-r", "-z", sha, "--", *FILES).split("\0")
        names = {row.split("\t", 1)[1] for row in rows if row.startswith(("100644 ", "100755 "))}
    else:
        names = {f for f in FILES if (repo / f).is_file() and not (repo / f).is_symlink()}

    def read(name):
        if name not in names:
            return ""
        try:
            return release.git(repo, "show", f"{sha}:{name}") if sha else (repo / name).read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return ""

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
            file = PureWindowsPath(name)
            if file.anchor or ".." in file.parts or ":" in name:
                continue
            if sha:
                row = release.git(repo, "ls-tree", sha, "--", ":(literal)" + name)
                if not row.startswith(("100644 ", "100755 ")):
                    continue
            else:
                local = repo / name
                if local.is_symlink() or not local.is_file() or not local.resolve().is_relative_to(repo.resolve()):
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
        result["missing_kinds"] = [k for k in kinds if not isinstance(cfg.get(k), dict)]
        for kind, fields in (("android", ["application_id"]), ("desktop", ["product_name", "publisher"])):
            if kind not in kinds or not isinstance(cfg.get(kind), dict):
                continue
            for field in fields:
                if field == "publisher" and not bundle.get("publisher"):
                    continue  # An inferred publisher is only a hint until the EXE is read.
                if draft[field] and draft[field] != cfg[kind].get(field):
                    wrong.append(f"{kind}.{field}")
    if not isinstance(current, str) or current not in versions or (
            mode == "managed" and versions[current] != versions[source]):
        wrong.append("version_source")
    if not wrong and not result["missing_kinds"]:
        try:
            release.checked_settings(cfg)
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
