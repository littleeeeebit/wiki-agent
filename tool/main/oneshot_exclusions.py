"""Project-wide owner exclusions survive design rewrites, slice changes and restored tests."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import unicodedata
from urllib.parse import unquote

from common import process, unescaped


def folded(text: str) -> str:
    # A path separator separates names. /srch/bookSearch is not the endpoint /srchBooks.
    return re.sub(r"[^\w/]+|_+", "", unicodedata.normalize("NFKC", unescaped(unquote(text))).casefold())


def terms(o: dict) -> list[str]:
    return [term for row in o.get("source_exclusions") or [] for term in row["terms"]]


def restricted(o: dict) -> list[str]:
    # Preserve opaque credential names even when a later rewrite removes the original call.
    return terms(o) + [key for row in o.get("source_exclusions") or [] for key in row.get("env", [])]


def credentials(o: dict, names: list[str]) -> set[str]:
    # Telemetry often describes masking another service's key. Bind the provider or need, not a mention.
    blocked = set()
    for call in (o.get("design") or {}).get("outside") or []:
        source = hit(names, call.get("target") or call.get("what") or "")
        for need in call.get("needs") or []:
            if (key := need.get("env")) and (source or hit(names, key) or hit(names, need.get("what") or "")):
                blocked.add(key.upper())
    return blocked


def current(o: dict, record: dict) -> bool:
    decisions = o.get("source_exclusions")
    return not decisions or (record.get("ts") or 0) > decisions[-1]["ts"]


def latest(o: dict) -> dict | None:
    last = (o.get("measures") or [None])[-1]
    return last if last and current(o, last) else None


def episode(o: dict):
    if o.get("source_exclusions") and not latest(o):
        return None
    return o.get("episode_from")


def added(o: dict, values: list[str]) -> list[str]:
    """Only owner input is accepted here. Never infer a global ban from a scoped requirement."""
    from common.errorlog import SECRET_TOKEN

    seen = set(map(folded, terms(o)))
    new = []
    for value in values:
        value = value.strip()
        name = folded(value)
        if SECRET_TOKEN.search(value) or re.search(r"(?i)\bbearer\s+|\b[a-f0-9]{32,}\b", value):
            raise ValueError("키 값은 등록할 수 없습니다. 서비스 이름이나 도메인을 입력해 주세요.")
        if not re.fullmatch(r"[\w. -]{3,100}", value) or len(name) < 3:
            raise ValueError("제외할 이름은 글자·숫자를 3개 이상 포함하고 100자 이내로 적어 주세요.")
        if name not in seen:
            new.append(value)
            seen.add(name)
    if not new or len(seen) > 64:
        raise ValueError("새로운 제외 이름을 입력해 주세요. 프로젝트마다 64개까지 등록할 수 있습니다.")
    return new


def prompt(o: dict) -> str:
    names = restricted(o)
    if not names:
        return ""
    return ("Owner exclusions for the whole project (all slices and restored checkpoints): "
            + json.dumps(names, ensure_ascii=False)
            + ". Remove these sources and their credentials from the active design, code, relays, fixtures, "
            "tests and measurement scripts. Never call them, even to probe availability. Preserve coverage "
            "with an allowed source. Report any scope conflict before running a command.\n\n")


def hit(names: list[str], text: str) -> str:
    if not names:
        return ""
    value = folded(text)
    return next((name for name in names if folded(name) in value), "")


def check(o: dict, value, where: str) -> None:
    if names := restricted(o):
        if name := hit(names, json.dumps(value, ensure_ascii=False, default=str)):
            raise ValueError(f"프로젝트 전체 제외 규칙 위반 — {where}에서 ‘{name}’ 발견")


def design(o: dict, requirements: list, sheet: dict, glossary: list) -> None:
    if not o.get("source_exclusions"):
        return
    for row in requirements:
        if row.get("status") != "not_applicable":
            check(o, {k: v for k, v in row.items() if k != "source"}, row["id"])
    for field, rows in sheet.items():
        bad = []
        for row in rows if isinstance(rows, list) else [rows]:
            if not isinstance(row, dict) or not row.get("id"):
                check(o, row, field)
            elif name := hit(restricted(o), json.dumps({k: v for k, v in row.items() if k != "rejected"},
                                                       ensure_ascii=False)):
                bad.append((row, name))
        if bad:
            from . import oneshot, oneshot_sheet

            detail = ", ".join(f"{field} {r['id']}에서 ‘{n}’ 발견" for r, n in bad)
            message = f"프로젝트 전체 제외 규칙 위반 — {detail}"
            if section := {**oneshot_sheet.CORE, **oneshot_sheet.KINDS}.get(field):
                raise oneshot.RowCorrection(message, section[0], [r for r, _ in bad])
            raise ValueError(message)
    check(o, glossary, "용어집")


def dropped(spec: dict, env: dict | None = None) -> set[str]:
    o = spec.get("oneshot") or {}
    names = restricted(o)
    if not names:
        return set()
    drop = {k.upper() for k in (os.environ if env is None else env) if hit(names, k)}
    return drop | credentials(o, names) | {key for row in o["source_exclusions"] for key in row.get("env", [])}


def filtered(spec: dict, env: dict | None) -> dict | None:
    if drop := dropped(spec, env):
        return {k: v for k, v in (os.environ if env is None else env).items() if k.upper() not in drop}
    return env


def hook_env(o: dict) -> dict[str, str]:
    if not (names := restricted(o)):
        return {}
    runners = [cmd for cmd in (o.get("runner"), o.get("review_runner"), o.get("after_measure_runner") or o.get("case_runner")) if cmd]
    return {"WIKI_AGENT_SOURCE_EXCLUSIONS": json.dumps({"names": names, "runners": runners})}


def active_design(spec: dict) -> None:
    o = spec["oneshot"]
    design(o, spec.get("requirements") or [], o.get("design") or {}, o.get("glossary") or [])


def check_files(path: Path, names: list[str], committed: bool = False) -> None:
    """The server and the pre-tool hook inspect the same Git file list."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=path, stdin=subprocess.DEVNULL, capture_output=True,
                              encoding="utf-8", errors="replace", timeout=10, **process.background_options())

    # The worktree must represent exactly the version going out. A local deletion cannot hide a committed call.
    if committed and git("diff", "--quiet", "HEAD", "--").returncode:
        raise ValueError("제외 규칙을 검사할 커밋과 작업트리가 다릅니다.")
    files = git("ls-files", "--cached", "--others", "--exclude-standard", "-z")
    files.check_returncode()
    scan(path, names, files.stdout, committed)


class ExcludedFiles(ValueError):
    """The files that must be repaired together before the next run."""
    def __init__(self, hits):
        self.paths = tuple(sorted(hits))
        summary = ", ".join(f"{path}에서 ‘{hits[path]}’ 발견" for path in self.paths[:12])
        super().__init__("프로젝트 전체 제외 규칙 위반 — " + summary)


def scan(path: Path, names: list[str], listing: str, committed: bool = False) -> None:
    """Also used from the build-session pre-tool hook, without importing the running server."""
    root = path.resolve()
    hits = {}
    for rel in filter(None, listing.split("\0")):
        file = root / rel
        if file.is_symlink() or not file.resolve().is_relative_to(root):
            raise ValueError("프로젝트 제외 규칙 검사 중 작업트리 링크를 발견했습니다.")
        if not committed and not file.exists():
            continue
        if name := hit(names, rel):
            hits[rel] = name
            continue
        with file.open("rb") as stream:
            start = stream.read(8192)
            if b"\0" in start and rel != ".wiki/blocked-hosts.json":
                continue
            text = (start + stream.read()).decode("utf-8", "replace")
        if rel == ".wiki/blocked-hosts.json":
            # Only a list of exact, owner-excluded hostnames is allowed here. No executable file is exempt.
            hosts = json.loads(text)
            if isinstance(hosts, list) and hosts and all(isinstance(x, str) and x in names and
                                               re.fullmatch(r"[a-z0-9.-]+\.[a-z]+", x) for x in hosts):
                continue
            raise ValueError("차단 호스트 파일에는 주인이 제외한 도메인만 적을 수 있습니다.")
        if name := hit(names, text):
            hits[rel] = name
    if hits:
        raise ExcludedFiles(hits)


def verify(path: Path, spec: dict, *, committed: bool = False) -> None:
    o = spec.get("oneshot") or {}
    if not (names := restricted(o)):
        return
    active_design(spec)
    try:
        check_files(path, names, committed)
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        raise ValueError(f"프로젝트 제외 검사 실패 — {type(exc).__name__}. 실행을 중단합니다.") from None


def refusal(path: Path, spec: dict) -> str:
    try:
        verify(path, spec, committed=True)
    except ValueError as exc:
        return str(exc)
    return ""
