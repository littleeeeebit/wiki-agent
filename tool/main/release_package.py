"""Project-packaged releases. Only approval may turn a checked candidate into a recoverable upload."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path

import android_owned

from . import github_release as gh
from . import release, release_desktop, release_detect, release_publish as publish, specs

PLATFORMS = {"windows": ("desktop",), "android": ("android",), "both": ("android", "desktop")}


def unavailable(version: str, prior: dict | None, tags: list[str]) -> str:
    tag = f"v{version}"
    if tag in tags or prior and release.parsed(tag) <= release.parsed(prior["tag_name"]):
        return f"{tag}은 이미 사용한 버전입니다. 카드를 다시 열어 새 버전을 선택하세요."
    return ""


CONTROLS = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")


def _normalize_notes(text):
    return text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")


def drafts(repo, sha, since, versions, cfg):
    paths = {v: f"docs/releases/{v}.md" for v in versions}
    if not paths:
        return {}
    rows = release.git(repo, "ls-tree", "-z", sha, "--", *paths.values()).split("\0")
    tracked = {row.partition("\t")[2] for row in rows if row.startswith(("100644 ", "100755 "))}
    source = cfg.get("notes_template")
    if source and not release_detect._regular(repo, sha, source):
        raise ValueError("notes_template 경로에 일반 파일이 필요합니다.")
    result = {}
    template = None
    for version, path in paths.items():
        if path in tracked and (notes := _normalize_notes(release.git(repo, "show", f"{sha}:{path}"))).strip():
            result[version] = notes
            continue
        if template is None:
            features = CONTROLS.sub("", publish.notes(repo, sha, since, False))[:cfg.get("features_max_chars")]
            marker = cfg["notes_marker"] + "\n\n" if "notes_marker" in cfg else ""
            template = (_normalize_notes(release.git(repo, "show", f"{sha}:{source}")) if source
                        else marker + "## Features\n\n{{FEATURES}}\n")
        result[version] = template.replace("{{VERSION}}", version).replace("{{FEATURES}}", features)
    return result


def validate_notes(notes, cfg):
    if not notes.strip():
        raise ValueError("릴리스 노트를 입력하세요.")
    if "notes_marker" in cfg and cfg["notes_marker"] not in notes.split("\n"):
        raise ValueError(f"릴리스 노트에 다음 줄이 필요합니다 — {cfg['notes_marker']}")
    if limit := cfg.get("features_max_chars"):
        sections = re.split(r"^## Features$", notes, flags=re.M)
        if len(sections) != 2:
            raise ValueError("릴리스 노트에 ## Features 섹션을 하나만 작성하세요.")
        body = re.split(r"^## ", sections[1], maxsplit=1, flags=re.M)[0]
        if CONTROLS.search(body) or not 0 < len(body.strip()) <= limit:
            raise ValueError(f"## Features 내용을 제어 문자 없이 1~{limit}자로 작성하세요.")


def _package_path(path: str, programs: Path) -> str:
    # The desktop shell can lack the user Python Scripts directory that a terminal inherits.
    for tool in ("cmake.exe", "ninja.exe"):
        if not shutil.which(tool, path=path):
            match = next(programs.glob(f"Python*/Scripts/{tool}"), None)
            if match and match.is_file():
                path = os.pathsep.join(filter(None, (path, str(match.parent))))
    return path


def _build(src: Path, repo: Path, cfg: dict, kit: dict, version: str, platform: str, halt: threading.Event, notes: str):
    note_file = src.parent / "prepared-release-notes.md"
    note_file.write_bytes(notes.encode())
    # MSBuild's nested Vulkan shader build exceeds MAX_PATH under the checkout.
    with tempfile.TemporaryDirectory(dir=src.anchor if os.name == "nt" else None, prefix="r") as target:
        base, masks = release.package_environment(kit, release_desktop.package_table(src, repo.name, {}))
        env = {**base, **release.build_version(src.parent, version, platform != "windows"),
               "RELEASE_REPO": str(repo), "RELEASE_NOTES_FILE": str(note_file),
               "RELEASE_VERSION_CODE": str(release.code(version)),
               "RELEASE_PLATFORM": platform, "CARGO_TARGET_DIR": target}
        if os.name == "nt" and env.get("LOCALAPPDATA"):
            env["PATH"] = _package_path(env.get("PATH", ""), Path(env["LOCALAPPDATA"]) / "Programs/Python")
        # A single packager can build both targets sequentially. Keep the same quiet limit throughout.
        budget = release.BUILD_SECONDS * len(PLATFORMS[platform])
        code, output, cut = specs.gate(cfg["build"], src, halt, env=env, timeout=budget, idle=release.QUIET_SECONDS, **masks)
        if code != 0:
            # A project packager can use signing credentials. Its output never reaches the card or a repair.
            if not cut and "is `cmake` not installed?" in output:
                raise ValueError("설치 파일 준비 실패 · 배포 환경에서 CMake를 실행할 수 없습니다. CMake 설치와 PATH를 확인하세요.")
            raise ValueError(f"설치 파일 준비 실패 ({cut or code}). 빌드 도구와 프로젝트의 배포 설정을 확인하세요.")


def _checked(src: Path, work: Path, cfg: dict, kit: dict, record: dict, before: dict, notes: str) -> dict:
    version, sha = record["version"], record["sha"]
    folder = release.owned(src / "artifacts" / "releases" / version)
    report = json.loads(release.plain(folder / "manifest.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256(notes.encode()).hexdigest()
    if (not notes.strip() or report != {"version": version, "source_commit": sha, "dirty": False,
                                        "notes_sha256": digest}
            or android_owned.sha256(release.plain(folder / "release-notes.md")) != digest
            or release.git(src, "rev-parse", "HEAD").strip() != sha or release.git(src, "status", "--porcelain").strip()):
        raise ValueError("빌드한 소스, 버전 또는 변경 내역이 확인한 커밋과 다릅니다.")
    stem = f"{cfg['product_name']}-{version}"
    names = {"android": f"{stem}-arm64.apk", "desktop": f"{stem}-windows-x64-setup.exe"}
    manifest, sums = [], []
    for kind in PLATFORMS[record["platform"]]:
        file = work / names[kind]
        shutil.copyfile(release.plain(folder / file.name), file)
        if kind == "android":
            facts = release.facts(file, kit)
            why = release.refused(facts, version, cfg, cfg["certificate"], before[kind])
        else:
            facts = release_desktop.facts(file)
            why = release_desktop.built_wrong(facts, version, cfg, before[kind])
        if why:
            raise ValueError(" · ".join(why))
        sums.append(f"{facts['sha256']}  {file.name}\n")
        manifest.append({"name": file.name, "path": str(file), "size": file.stat().st_size, "sha256": facts["sha256"]})
    checksum = work / "SHA256SUMS.txt"
    checksum.write_bytes("".join(sums).encode())
    if release.plain(folder / checksum.name).read_text(encoding="utf-8") != "".join(sums):
        raise ValueError("프로젝트의 SHA256SUMS.txt가 검사한 설치 파일과 다릅니다.")
    manifest.append({"name": checksum.name, "path": str(checksum), "size": checksum.stat().st_size,
                     "sha256": android_owned.sha256(checksum)})
    return {"notes": notes, "manifest": manifest, "title": record["tag"]}


def prepare(repo: Path, remote: str, sha: str, version: str, platform: str, halt: threading.Event,
            *, bump=None, notes=None, progress=lambda stage: None) -> dict:
    progress("checking")
    if platform not in PLATFORMS or release.remote(repo) != remote or release.pin(repo) != sha:
        raise ValueError("저장소, main 또는 배포 대상이 바뀌었습니다. 카드를 다시 열어 주세요.")
    if release_detect.detect(repo, sha)["status"] in release_detect.NEEDS_SETUP:
        raise ValueError("배포 설정 정비가 필요합니다. 카드를 다시 열어 정비 PR을 먼저 진행하세요.")
    cfg = release.settings(repo, sha)
    if "package" not in cfg:
        raise ValueError("프로젝트 패키지 설정과 버전을 다시 확인하세요.")
    kinds = PLATFORMS[platform]
    slug = gh.slug(remote)
    seen = len(publish.ledger(remote)["attempts"])
    listed = gh.releases(slug)
    prior, taken = publish.latest(listed), gh.tags(slug)
    first = release.seed(repo, sha, cfg["version_source"])
    release.accepted(version, [publish._shape(r) for r in listed], taken, bump, first, PLATFORMS["both"])
    if reason := unavailable(version, prior, taken):
        raise ValueError(reason)
    if notes is None:
        since = prior and (gh.tag(slug, prior["tag_name"]) or prior["tag_name"])
        notes = drafts(repo, sha, since, [version], cfg["package"])[version]
    notes = _normalize_notes(notes)
    validate_notes(notes, cfg["package"])
    kit = release.tools({"android": cfg["package"]}) if "android" in kinds else {}
    attempt = secrets.token_hex(12)
    with publish.working(remote, attempt):
        record = publish.reserve(remote, {"id": attempt, "remote": remote, "repo": str(repo), "sha": sha,
            "version": version, "tag": f"v{version}", "platform": platform, "started": time.time(), "state": "pending"}, seen)
        try:
            work = release.owned(release.place(repo, attempt))
            work.mkdir(parents=True)
            before = {}
            if "android" in kinds:
                before["android"] = publish.previous_facts(slug, listed, work / "previous", kit)
                if before["android"] and before["android"]["certs"] != [cfg["package"]["certificate"]]:
                    raise ValueError("이전 APK의 서명과 설정이 다릅니다. 기존 키를 확인하거나 Windows만 선택하세요.")
            if "desktop" in kinds:
                before["desktop"] = publish.previous_installer(slug, listed, work / "previous")
            src = release.checkout(repo, sha, attempt)
            if (src / "artifacts" / "releases" / version).exists():
                raise ValueError("빌드 전부터 배포 파일이 있습니다.")
            progress("building")
            _build(src, repo, cfg["package"], kit, version, platform, halt, notes)
            progress("verifying")
            checked = _checked(src, work, cfg["package"], kit, record, before, notes)
            release.discard(repo, f"{attempt}/src")
            publish._go(halt)
        except Exception as exc:
            return publish._ended(record, "failed", reason=str(exc) or type(exc).__name__)
        # Recovery cannot see a manifest and a pending state together before approval.
        return publish.update(remote, attempt, state="prepared", **checked)


def approve(repo: Path, remote: str, sha: str, version: str, attempt: str, halt: threading.Event) -> dict:
    if release.remote(repo) != remote or release.pin(repo) != sha:
        raise ValueError("저장소 또는 main이 바뀌어 새 빌드가 필요합니다.")
    slug = gh.slug(remote)
    with publish.working(remote, attempt):
        if reason := unavailable(version, publish.latest(gh.releases(slug)), gh.tags(slug)):
            raise ValueError(reason)
        with release.held(folder := publish._folder(remote)):
            book = publish._read(folder)
            last = book["attempts"][-1] if book["attempts"] else {}
            if (last.get("state") != "prepared" or last["id"] != attempt or last["sha"] != sha
                    or last["version"] != version or last["repo"] != str(repo)):
                raise ValueError("확인한 설치 파일이 최신 배포 후보와 다릅니다.")
            for item in last["manifest"]:
                publish._present(item)
            publish._go(halt)
            last.update(state="pending", approved=time.time())
            publish._write(folder, book)
        with gh.stopping(halt):
            return publish._tried(lambda: publish._finish(remote, attempt, halt), halt)
