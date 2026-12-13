"""Project-packaged releases. Only approval may turn a checked candidate into a recoverable upload."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path

import android_owned

from . import github_release as gh
from . import release, release_desktop, release_publish as publish, specs

PLATFORMS = {"windows": ("desktop",), "android": ("android",), "both": ("android", "desktop")}


def unavailable(version: str, prior: dict | None, tags: list[str]) -> str:
    tag = f"v{version}"
    if tag in tags or prior and release.parsed(tag) <= release.parsed(prior["tag_name"]):
        return f"{tag}은 이미 사용한 버전입니다. 새 버전 번호와 변경 내역을 main에 반영하세요."
    return ""


def _build(src: Path, repo: Path, cfg: dict, kit: dict, version: str, platform: str, halt: threading.Event):
    # MSBuild's nested Vulkan shader build exceeds MAX_PATH under the checkout.
    with tempfile.TemporaryDirectory(dir=src.anchor if os.name == "nt" else None, prefix="r") as target:
        env = {**release.environment(kit), "RELEASE_REPO": str(repo), "RELEASE_VERSION": version,
               "RELEASE_PLATFORM": platform, "CARGO_TARGET_DIR": target}
        # A single packager can build both targets sequentially. Keep the same quiet limit throughout.
        budget = release.BUILD_SECONDS * len(PLATFORMS[platform])
        code, _, cut = specs.gate(cfg["build"], src, halt, env=env, timeout=budget, idle=release.QUIET_SECONDS)
        if code != 0:
            # A project packager can use signing credentials. Its output never reaches the card or a repair.
            raise ValueError(f"설치 파일 준비 실패 ({cut or code}). 빌드 도구와 프로젝트의 배포 설정을 확인하세요.")


def _checked(src: Path, work: Path, cfg: dict, kit: dict, record: dict, before: dict) -> dict:
    version, sha = record["version"], record["sha"]
    folder = release.owned(src / "artifacts" / "releases" / version)
    report = json.loads(release.plain(folder / "manifest.json").read_text(encoding="utf-8"))
    notes = release.git(src, "show", f"{sha}:docs/releases/{version}.md")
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
            *, progress=lambda stage: None) -> dict:
    progress("checking")
    if platform not in PLATFORMS or release.remote(repo) != remote or release.pin(repo) != sha:
        raise ValueError("저장소, main 또는 배포 대상이 바뀌었습니다. 카드를 다시 열어 주세요.")
    cfg = release.settings(repo, sha)
    if "package" not in cfg or release.seed(repo, sha, cfg["version_source"]) != version:
        raise ValueError("프로젝트 패키지 설정과 버전을 다시 확인하세요.")
    kinds = PLATFORMS[platform]
    kit = release.tools({"android": cfg["package"]}) if "android" in kinds else {}
    slug = gh.slug(remote)
    seen = len(publish.ledger(remote)["attempts"])
    listed = gh.releases(slug)
    if reason := unavailable(version, publish.latest(listed), gh.tags(slug)):
        raise ValueError(reason)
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
            _build(src, repo, cfg["package"], kit, version, platform, halt)
            progress("verifying")
            checked = _checked(src, work, cfg["package"], kit, record, before)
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
