"""Release step 4 (`docs/plans/release/0-overview.md`, "When an attempt fails"). A release attempt whose build or
checks failed in a way a source change can fix becomes an ordinary task. Its spec is made here, and its first
turn is started as `[시작]` starts one. The agent works on its own branch in a linked worktree at the commit the
attempt pinned, never in the person's checkout, and its pull request goes through the ordinary review loop. The
release attempt has already ended as failed. Publishing the merged fix is a new press, because one press
authorizes only the commit it pinned.

The repair agent never gets the release key or its password. The spec carries only the failure, with secrets
redacted, and the build that produced it ran without GitHub tokens or the key password in its environment."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from fastapi import HTTPException

from common import errorlog, host, worktree_home
from workspace import checkout, remove

from . import channels, specs, work

EVIDENCE = 6000   # characters of the failure the spec carries; the build log's tail is already cut to 40 lines


def spec_for(repo: Path, record: dict, gate: str) -> dict:
    """The repair task's spec: the failed attempt's facts, what is out of bounds, and the repository's gate."""

    failure = errorlog.redact(record["repair"]["needed"])[-EVIDENCE:]   # a build log can echo a token
    block = {
        "goal": f"Fix what made the release build of {record['tag']} fail, so the next release press of "
                f"`{record.get('base') or 'main'}` builds and passes its checks",
        "out": ["Any adapter change outside [release]", "Version files in the source: the release injects the version at build time and never edits them",
                "The release key, its password and signing: they are the server's and outside this task",
                "Publishing: merging the fix and pressing release again are the person's"],
        "done": [],
        "grounds": {"pages": [], "files": [".wiki/adapter.toml"], "rules": []},
        "decisions": [{"what": f"The release attempt {record['id']} for {record['tag']} at {record['sha'][:12]} "
                               f"failed: {failure}",
                       "why": "The release step builds each of the adapter's `[release.android]` and "
                              "`[release.desktop]` commands with RELEASE_VERSION, RELEASE_VERSION_CODE and "
                              "RELEASE_TAURI_CONFIG set, then checks the APK's versionName, versionCode, application "
                              "ID, ABI and that it is not debuggable, and the Windows installer's and app EXE's "
                              "version, product name and publisher",
                       "rejected": "Retrying the same commit: a press publishes only the commit it pinned"}],
    }
    return {**specs.fields(repo, block, gate), "adapter": "release"}


def start(repo: Path, record: dict) -> str:
    """The repair task for `record`: a linked worktree on a new branch at the commit the attempt pinned, its
    spec, and its first turn. The person's checkout is never switched, and nothing in it is carried over. The
    pull request goes to the branch the attempt pinned. The ID is returned once the spec is saved: a turn that
    cannot start raises `Started`, and the task waits in its worktree for the person."""

    return pinned(repo, f"release-fix-{record['version'].replace('.', '-')}", record["sha"],
                  lambda gate: spec_for(repo, record, gate),
                  {"focus": "release", "remote": record["remote"], "attempt": record["id"], "plan": None},
                  record.get("base") or "main", cell=release_cell(repo))


def release_cell(repo: Path) -> dict:
    return work.work_model(repo.name) or {"model": channels.LOCAL.get("model", "")}


def task_path(repo: Path, spec: dict) -> Path:
    """The adopted task's own worktree, as the selected project lists it."""

    return work.ours(spec["worktree"], repo)


def task_cell(spec: dict) -> dict:
    """The worker a task's session runs on: the one its spec pinned, else the project's chosen one."""

    return work.for_spec(spec)


def send(spec: dict, path: Path, text: str) -> None:
    """An instruction into a task's own session at `path`, with the worker its spec pins."""

    work.say(work.Order(path=str(path), text=text, **work.for_spec(spec)))


def pinned(repo: Path, name: str, at: str, fields, source: dict, base: str, *, cell: dict, start_head: str | None = None,
           prepare=None) -> str:
    """An ordinary task on its own branch, named from `name`, in a linked worktree at the commit `at`; its spec
    (`fields(gate)` and `source`) and its first turn. `prepare(path)` may commit in the new worktree before the
    spec is saved, as a revert does. The diff the task is read against starts at `start_head`, `at` by default.
    Release repairs and `[화면 개선]`'s adopted candidates and reverts start here."""

    try:
        cell = work.checked_cell(cell)
    except HTTPException as exc:
        raise ValueError(exc.detail) from exc
    known = channels.repo_for(repo.name)   # the turn's end looks the task's project up by name
    if known is None or known.resolve() != repo.resolve():
        raise ValueError(f"`{repo.name}` 은 이 서버가 아는 프로젝트가 아니다 — 수정 작업이 끝날 곳이 없다")
    top, common, _ = checkout(repo)
    if not top or top != common:   # a task worktree is made beside the original checkout only
        raise ValueError(f"`{repo}` 는 연결된 작업트리라 수정 작업을 만들 수 없다 — 원본 체크아웃을 프로젝트로 골라라")
    now = time.time()
    # `_lock` before `_files`, the order `specs.started` takes them in. The hold is taken before the spec is
    # saved, so no other request can take the new worktree before its first turn does.
    with specs._lock, specs._files:
        sid = specs.unique(repo, name)
        path = worktree_home(Path(top)) / sid   # where `create` puts it, spelled as it will
        # Held before it exists: a refused hold has made nothing, and rollback removes only what this made.
        release = specs.hold(work._busy, specs._lock, str(path), "그 작업트리를 다른 요청이 쓰고 있다", kind="turn")
        try:
            path = specs.create(repo, sid, linked=True, base=at)
        except BaseException:
            release()
            raise
        made = at
        try:
            if prepare:
                prepare(path)
                made = specs.sh(["git", "rev-parse", "HEAD"], path).stdout.strip()
            gate = specs.gate_of(repo, path)   # the pinned commit's gate, not the person's branch's
            if not gate:
                raise ValueError("연결 먼저 — 고정한 커밋의 `.wiki/adapter.toml` 에 `gate_cmd` 가 없다")
            specs.save({"id": sid, "repo": repo.name, "rev": 1, **fields(gate), "source": {**source, "turn": now},
                        "state": "작업 중", "stopped": None, "worktree": str(path), "branch": sid,
                        "base": base, "return_branch": base,
                        "start_head": start_head or at, "pr": None, "report": None, "gate": None, "fault": None,
                        "cell": cell,
                        "history": [{"ts": now, "state": "정리됨"}, {"ts": now, "state": "작업 중"}]})
        except BaseException as exc:
            try:
                left = undo(repo, path, sid, made)   # while still held
            finally:
                release()
            if left and isinstance(exc, Exception):
                raise RuntimeError(f"{exc} — 정리하지 못한 것: {left}") from exc
            raise
    try:
        try:
            work.forget(path)
            chat = work.session(path, cell["model"], cell["effort"], cell["fast"])
            work.begin(path, chat, "Start.", release, work.Run(chat, task=True), decide=True)
        except BaseException:
            release()
            raise
    except Exception as exc:
        raise Started(sid, exc) from exc
    return sid


def unshared(spec: dict | None) -> dict:
    """`work.session`'s `ChatSession` arguments for `spec`: a release repair's agent starts without the server's
    GitHub tokens, every time its session is made, since the server publishes its pull request."""

    return {"env": dict.fromkeys(host.TOKENS)} if ((spec or {}).get("source") or {}).get("focus") in ("release", "release-setup") else {}


def undo(repo: Path, path: Path, branch: str, sha: str) -> str:
    """The worktree and branch of a task whose spec was never saved, since nothing would own them; what is left
    is returned, empty when nothing is. The branch goes only while it still points at the commit it was made at
    and no other checkout stands on it. It never raises: what it could not do is part of what is left."""

    try:
        remove(repo, path, force=True, keep_branch=True)
    except Exception as exc:  # noqa: BLE001 — a timeout too; the caller's failure stays the one reported
        return f"작업트리 {path} ({type(exc).__name__}: {exc}), 브랜치 {branch}"
    try:
        folder = f"작업트리 폴더 {path} (다른 프로세스가 쥐고 있다)" if path.exists() else ""
    except OSError as exc:   # a folder whose metadata cannot be read may still be there
        folder = f"작업트리 폴더 {path} (확인하지 못했다: {exc})"

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=30)

    try:
        trees = git("worktree", "list", "--porcelain")
        if trees.returncode or f"branch refs/heads/{branch}" in trees.stdout.splitlines():
            ref = f"브랜치 {branch} (다른 체크아웃이 쓰고 있거나 확인하지 못했다)"
        else:
            done = git("update-ref", "-d", f"refs/heads/{branch}", sha)
            ref = f"브랜치 {branch} ({done.stderr.strip() or done.returncode})" if done.returncode else ""
    except Exception as exc:  # noqa: BLE001
        ref = f"브랜치 {branch} ({type(exc).__name__}: {exc})"
    return ", ".join(part for part in (folder, ref) if part)


class Started(Exception):
    """The spec was saved as `task`, but its start was refused."""

    def __init__(self, task: str, cause: Exception):
        super().__init__(f"{task}: {getattr(cause, 'detail', None) or cause}")
        self.task = task
