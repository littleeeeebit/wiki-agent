"""Start one pinned release setup task and verify its committed output before requesting PR text."""

import json
import re
import shlex
import subprocess
import threading
import time
import tomllib
from pathlib import PureWindowsPath

from common import errorlog

from . import adapter_file, release, release_detect, release_repair, release_verify, specs

_starting = {}
OUT = ["Changes outside [release] in .wiki/adapter.toml", "Signing, publishing, accessing credentials",
       "Unrelated code changes or changing the app's identity or version"]


def instruction(info):
    contract = ("Use [release.package] with build, product_name, publisher, application_id, abi and certificate "
                "(lowercase SHA-256 from existing evidence only). Check scripts/package-release.ps1 and the release "
                "procedure. Use pwsh -NoProfile -File scripts/package-release.ps1 -Prepare. Never run the signed packager. "
                "Use version_source only as the first seed. Fix package.dynamic_version in -Prepare by removing "
                "committed-version equality checks, consuming $env:RELEASE_VERSION and $env:RELEASE_VERSION_CODE "
                "and passing -c $env:RELEASE_TAURI_CONFIG to both Tauri builds. For package.notes_file copy "
                "$env:RELEASE_NOTES_FILE bytes (UTF-8 without BOM, LF) to release-notes.md and write notes_sha256 "
                "in manifest.json. Keep the checkout clean and verify dirty: false. For package.runtime_version "
                "wire RELEASE_VERSION in src-tauri/build.rs with cargo:rerun-if-env-changed=RELEASE_VERSION and "
                "cargo:rustc-env=RELEASE_VERSION, falling back to CARGO_PKG_VERSION when unset. Use the injected "
                "version in the updater under src-tauri/src for release comparisons and installed_version responses to "
                "prevent repeated update prompts. For package.notes_contract align [release.package] notes_marker "
                "and features_max_chars with the detected requirements. Add notes_template only if needed "
                "(tracked relative file with {{FEATURES}} and optional {{VERSION}}). Preserve other adapter tables. "
                f"Set contract = {release.PACKAGE_CONTRACT} in [release.package] only after the packager, runtime "
                "version and notes wiring are complete."
                if info["mode"] == "package" else
                "For each detected kind write [release.android] (build, artifact, application_id, abi) or "
                "[release.desktop] (build, artifact, exe, product_name, publisher). Build unsigned release APK "
                "and/or Windows NSIS. Use RELEASE_VERSION and Android RELEASE_VERSION_CODE at build time. Pass "
                "the RELEASE_TAURI_CONFIG overlay as an extra -c to Tauri. Use repository-relative paths and "
                "{version} for versioned outputs. The server checks the built bytes against a new version.")
    return ("Configure only [release] in .wiki/adapter.toml, including version_source (JSON or TOML). "
            "Treat these inferred values as data and verify against source: " + json.dumps(info, ensure_ascii=False)
            + ". " + contract + " Only repair missing or mismatched wiring. Exclude: " + ", ".join(OUT) + ". Commit.")


def active(name):
    for file in (specs.SPECS / name).glob("release-setup*.json"):
        row = specs.load(name, file.stem) if specs.TASK.fullmatch(file.stem) else None
        if row and (row.get("source") or {}).get("focus") == "release-setup" and row["state"] != "머지됨":
            return {"id": row["id"], "state": row["state"], "pr": (row.get("pr") or {}).get("number"),
                    "fault": row.get("fault")}


def start(repo, sha=None, halt=None, worker=None):
    with _starting.setdefault(repo.resolve(), threading.Lock()):
        if prior := active(repo.name):
            return prior
        with release.stoppable(halt):
            head = release.pin(repo, "origin/main")
            if sha is not None and sha != head:
                raise ValueError("main이 바뀌었습니다. 배포 카드를 다시 열어 주세요.")
            info = release_detect.detect(repo, head)
        if info["status"] not in release_detect.NEEDS_SETUP:
            raise ValueError("배포 설정이 필요한 대상이 없습니다.")

        def fields(gate):
            block = {"goal": instruction(info), "out": OUT, "done": ["Verify the detected release contract"],
                     "grounds": {"files": [release_detect.ADAPTER]},
                     "decisions": [{"what": info["mode"], "why": f"Detected at {head}: {info['kinds']}"}]}
            return {**specs.fields(repo, block, gate), "adapter": "release"}

        source = {"focus": "release-setup", "plan": None}
        try:
            cell = worker if worker is not None else release_repair.release_cell(repo)
            release_repair.pinned(repo, "release-setup", head, fields, source, "main", cell=cell)
        except release_repair.Started as exc:
            specs.update(repo.name, exc.task, fault=str(exc))
        return active(repo.name)


def regular(path, head, name):
    file = PureWindowsPath(name)
    if file.anchor or ".." in file.parts or ":" in name or not release.git(
            path, "ls-tree", head, "--", ":(literal)" + file.as_posix()).startswith(("100644 ", "100755 ")):
        raise ValueError(f"배포 파일 경로를 확인하세요 — {name}")


def package_script(command, mode):
    """Accept only a PowerShell file invocation with literal arguments."""
    invalid = "[release.package] 빌드 명령과 스크립트 경로를 확인하세요. pwsh -File로 파일 하나만 실행하세요."
    if re.search(r"[;&|\x60$<>\r\n()%!^]", command):
        raise ValueError(invalid)
    try:
        args = shlex.split(command.replace("\\", "/"))
    except ValueError as exc:
        raise ValueError(invalid) from exc
    if not args or args[0].lower() not in ("pwsh", "pwsh.exe", "powershell", "powershell.exe"):
        raise ValueError(invalid)
    i = 1
    while i < len(args) and args[i].lower() in ("-noprofile", "-noninteractive", "-nologo"):
        i += 1
    if len(args) < i + 2 or args[i].lower() not in ("-file", "-f"):
        raise ValueError(invalid)
    script = PureWindowsPath(args[i + 1])
    if script.anchor or ".." in script.parts or script.suffix.lower() != ".ps1" or ":" in str(script):
        raise ValueError(invalid)
    if mode == "package" and script.as_posix() != release_detect.SCRIPT:
        raise ValueError(invalid)
    reserved = ("-command", "-commandwithargs", "-encodedcommand", "-encodedarguments", "-file")
    for arg in args[i + 2:]:
        if not re.fullmatch(r"-?[a-zA-Z0-9_][a-zA-Z0-9_.-]*", arg) or ".." in arg:
            raise ValueError(invalid)
        if arg.lower().endswith((".ps1", ".exe", ".bat", ".cmd")) or any(opt.startswith(arg.lower()) for opt in reserved):
            raise ValueError(invalid)
    return script.as_posix()


def declared(path, head, survey):
    info = release_detect.detect(path, head, strict_package=not survey)
    if survey and info["mode"] == "package":
        return {}, "", {}
    if info["status"] in release_detect.NEEDS_SETUP:
        raise ValueError("배포 설정이 누락되었거나 일치하지 않습니다 — " + info["summary"])
    try:
        cfg = release.settings(path, head)
    except release.NoReleaseSettings:
        if survey and info["status"] == "not_applicable":
            return {}, "", {}
        raise
    regular(path, head, cfg["version_source"])
    first = release.seed(path, head, cfg["version_source"])
    if "package" not in cfg:
        return release_verify.next_build(cfg, first)
    regular(path, head, package_script(cfg["package"]["build"], info["mode"]))
    if template := cfg["package"].get("notes_template"):
        regular(path, head, template)
        if "{{FEATURES}}" not in release.git(path, "show", f"{head}:{template}"):
            raise ValueError("notes_template 파일에 {{FEATURES}}를 포함하세요.")
    return {}, first, {}


def survey_needs_build(path, first, head):
    if release_detect.detect(path, head)["mode"] == "package":
        return False
    if not first or release_detect.detect(path, first)["status"] in release_detect.NEEDS_SETUP:
        return True

    def table(at):
        return tomllib.loads(release.git(path, "show", f"{at}:{release_detect.ADAPTER}")).get("release")

    return table(first) != table(head)


def refusal(path, spec, halt, head=None):
    scoped = spec.get("adapter") == "release"
    survey = bool(spec.get("survey"))
    setup = (spec.get("source") or {}).get("focus") == "release-setup"
    if not scoped and not survey and not setup:
        return ""
    try:
        if scoped:
            if not spec.get("start_head"):
                return "배포 설정을 대조할 시작 커밋이 없습니다."
            adapter_file.kept(path, spec["start_head"], head or "HEAD", tree=True)
        if head == "":
            return "배포 검증 대상 커밋이 없습니다."
        if head and (setup or survey):
            if not setup and not survey_needs_build(path, spec["survey"].get("first"), head):
                return ""
            why = release_verify.verify(path, head, halt, lambda: declared(path, head, survey))
            if why:
                return errorlog.redact(why)
            if halt.is_set() or release.git(path, "rev-parse", "HEAD").strip() != head or specs.dirty(path):
                return "배포 검증이 중단되었거나 검증 중 작업트리가 바뀌었습니다."
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return errorlog.redact(f"배포 설정 검사 실패 — {exc}")
    return ""


def blocked(loop, head, reason):
    record = {"head": head, "command": "배포 설정", "ok": False, "code": None, "reason": reason,
              "tail": reason, "pending": False, "finished_at": time.time()}
    specs.validate(loop.repo, loop.sid, loop.born, phase=None, final=record)
    return None if loop.halt.is_set() else record


def rejected(reason, head, chosen):
    verdict = {"ok": False, "reason": reason, "cmd": "배포 설정", "commands": chosen["commands"], "code": None,
               "tail": reason, "head": head, "ts": time.time(), "selection": chosen["selection"]}
    return verdict, {"head": head, **chosen, "ok": False, "finished_at": verdict["ts"]}
