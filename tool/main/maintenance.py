"""Prepare wiki documents on the PR branch after an explicit merge request."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path

import debt
from common import errorlog
from common import indexes as receipts

from agent import deepseek

from . import architecture, prerequisite_review, query, repo_tools, runtime, specs, work


def git(path: Path, *args: str) -> str:
    done = specs.sh(["git", *args], path, 120)
    if done.returncode:
        raise ValueError(specs.said(done))
    return done.stdout if "-z" in args else done.stdout.strip()


def publish(path: Path, spec: dict) -> None:
    """Push the preparation commit to the PR branch, never while declared local evidence leaked."""
    done = prerequisite_review.push(path, spec, ["git", "push", "origin", f"HEAD:refs/heads/{specs.branch_of(spec)}"])
    if done.returncode:
        raise ValueError(specs.said(done))


_EMPTY_DIFF = hashlib.sha256(b"").hexdigest()


def changes(path: Path) -> set[str]:
    staged = set(git(path, "diff", "--cached", "--name-only", "-z").split("\0")) - {""}
    unstaged = set(git(path, "diff", "--name-only", "-z").split("\0")) - {""}
    # Untracked decision records, managed Claude settings and unstaged hook metadata wait outside
    # maintenance commits; a tracked/staged record or non-hook edit to those paths still counts.
    untracked = {n for n in git(path, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
                 if n and not receipts.harvested(n) and not specs.managed_claude_settings(path, n)}
    return staged | {n for n in (unstaged | untracked) if not receipts.hook_file(path, n)}


def _unstaged_hook_files(path: Path) -> list[str]:
    staged = set(git(path, "diff", "--cached", "--name-only", "-z").split("\0")) - {""}
    return [name for name in receipts.HOOK_FILES if name not in staged and receipts.hook_file(path, name)]


def _working_diff(path: Path, exclude: list[str] = ()) -> str:
    args = ["diff", "HEAD", "--binary"]
    if exclude:
        args += ["--", ".", *(f":(exclude,literal){name}" for name in exclude)]
    return hashlib.sha256(git(path, *args).encode("utf-8")).hexdigest()


def maintained(name: str) -> bool:
    """A file merge preparation may change: documents (`GUIDE.MD` too, as Windows collects it),
    `.omm` and the wiki indexes."""
    return name.lower().endswith(".md") or name.startswith(".omm/") or name in receipts.INDEXES


def same(path: Path, name: str) -> bool:
    """`name`'s bytes on disk are HEAD's blob, whatever an index flag says."""
    on_disk = specs.sh(["git", "hash-object", "--", name], path)
    committed = specs.sh(["git", "rev-parse", "--verify", "--quiet", f"HEAD:{name}"], path)
    return not on_disk.returncode and not committed.returncode and on_disk.stdout.strip() == committed.stdout.strip()


def hidden(path: Path, saved: dict) -> list[str]:
    """Files preparation may write that carry skip-worktree or assume-unchanged, each proven
    nobody's work: HEAD's bytes, the start hook's receipt, or this preparation's own saved
    output (`saved`, from an interrupted run being retried). Those flags hide an edit from
    status — ai-companion's indexes carried one, and `add` then refused them as outside the
    sparse checkout — so an edit they hide stops preparation before anything is written."""
    rows = git(path, "--literal-pathspecs", "ls-files", "-v", "-z").split("\0")
    names = [row[2:] for row in rows if row[1:2] == " " and (row[0] == "S" or row[0].islower())
             and (maintained(row[2:]) or row[2:] == debt.RATCHET)]
    unknown = [name for name in names if not same(path, name)
               and not (name in receipts.INDEXES and receipts.rebuilt(path, name))
               and not (saved.get(name) and saved[name] == outputs_hash(path / name))]
    if unknown:
        raise ValueError("색인 플래그(skip-worktree·assume-unchanged)로 숨긴 변경이 있다 — 보존한 뒤 머지를 다시 요청하세요: "
                         + ", ".join(sorted(unknown)))
    return names


def outputs_hash(file: Path) -> str | None:
    return hashlib.sha256(file.read_bytes()).hexdigest() if file.is_file() else None


def documents_only(path: Path, old: str, new: str) -> bool:
    """`new` descends from `old` and changes nothing but what preparation may."""
    if specs.sh(["git", "merge-base", "--is-ancestor", old, new], path).returncode:
        return False
    # Without rename detection a renamed source shows its deleted side too.
    names = specs.sh(["git", "diff", "--no-renames", "--name-only", "-z", old, new], path)
    return not names.returncode and all(maintained(name) for name in names.stdout.split("\0") if name)


def waiting(spec: dict, n: int, reason: str) -> dict:
    """`spec`, its clicked merge told that the final gate failed and round `n` repairs it: the merge
    screen said "review and final gate in progress" through hours of repair (ai-generation #60)."""
    if spec.get("merge_request"):
        why = reason.partition("\n")[0]   # the gate's tail follows its first line
        specs.merge_progress(spec["repo"], spec["id"], f"최종 검증 실패 — 고치는 중 R{n} · {why}"[:300], "waiting_review")
    return spec


def repaired(path: Path, spec: dict) -> str:
    """HEAD after a final gate's repair. Only a document repair stays inside the click
    (`loop.requested_merge`); a code repair cancels it now, not after the next review and gate."""
    head = specs.sh(["git", "rev-parse", "HEAD"], path).stdout.strip()
    request = spec.get("merge_request") or {}
    if request.get("head") and head != request["head"] and not documents_only(path, request["head"], head):
        specs.update(spec["repo"], spec["id"], merge_request=None)
        specs.merge_progress(spec["repo"], spec["id"], "최종 검증 실패를 코드로 고쳤다 — 머지 요청 취소, 새 리뷰·최종 검증 뒤 다시 머지하세요",
                             "blocked")
    return head


def outputs(path: Path, repo: Path | None = None) -> dict:
    names = changes(path)
    if not repo_tools.is_hub(repo or path):
        names |= {name for name in receipts.INDEXES if (path / name).exists()}
    return {"files": {name: outputs_hash(path / name) for name in sorted(names)},
            "working": _working_diff(path, _unstaged_hook_files(path)),
            "staged": hashlib.sha256(git(path, "diff", "--cached", "--binary").encode("utf-8")).hexdigest()}


def _comparable_legacy_hooks(saved: dict, repo: Path, path: Path) -> dict:
    excluded = _unstaged_hook_files(path)
    if not excluded:
        return saved
    current = outputs(path, repo)
    legacy_hooks = {name for name in excluded if name in saved["files"] and name not in current["files"]}
    if not legacy_hooks:
        return saved
    stripped = {name: value for name, value in saved["files"].items() if name not in legacy_hooks}
    if stripped != current["files"] or saved.get("staged") != current["staged"]:
        return saved
    if saved.get("working") == _working_diff(path):
        return {**saved, "files": stripped, "working": current["working"]}
    tracked_diff = {n for n in git(path, "diff", "--name-only", "HEAD", "-z").split("\0") if n}
    if current["working"] == _EMPTY_DIFF and tracked_diff <= legacy_hooks:
        return {**saved, "files": stripped, "working": current["working"]}
    return saved


def comparable(saved: dict | None, repo: Path, path: Path | None = None) -> dict | None:
    if saved and repo_tools.is_hub(repo):
        saved = {**saved, "files": {name: value for name, value in saved["files"].items()
                                     if name not in receipts.INDEXES}}
    if path is not None and isinstance(saved, dict) and isinstance(saved.get("files"), dict):
        return _comparable_legacy_hooks(saved, repo, path)
    return saved


def _restore_eol_only(path: Path, saved_files: dict) -> None:
    for row in specs.status(path).stdout.splitlines():
        if row[:3] != " M ":
            continue
        name = row[3:].strip('"')
        if name not in saved_files or not (maintained(name) or name == debt.RATCHET):
            continue
        if (specs.sh(["git", "diff", "--quiet", "HEAD", "--", name], path).returncode == 0
                and specs.sh(["git", "diff", "--cached", "--quiet", "--", name], path).returncode == 0):
            git(path, "--literal-pathspecs", "checkout", "--", name)


def set_aside(path: Path, spec: dict) -> bool:
    """Stash an interrupted preparation's outputs, still exactly what it saved, before a gate checks
    HEAD. A click whose final proof went stale (ai-companion: the gate command changed) kicks the
    gate, which counted the outputs as somebody's uncommitted work and stopped twice. The snapshot
    fingerprints the whole tree, so only paths preparation may write qualify, and they go to a stash,
    never away: a person's document edit made while preparation ran is kept there too. Anything
    else in the tree keeps the stop; a fresh preparation follows the gate."""
    receipt = spec.get("maintenance") or {}
    if receipt.get("state") != "interrupted":
        return False
    repo = query.channels.repo_for(spec["repo"]) or path
    saved = comparable(receipt.get("outputs"), repo, path)
    if git(path, "rev-parse", "HEAD") != receipt.get("head") or saved != outputs(path, repo)             or not all(maintained(name) or name == debt.RATCHET for name in saved["files"]):
        return False
    flagged = hidden(path, saved["files"])
    try:
        for flag in ("--no-skip-worktree", "--no-assume-unchanged"):   # together, only the last applies
            if flagged:
                git(path, "--literal-pathspecs", "update-index", flag, "--", *flagged)
        if names := sorted(changes(path)):
            git(path, "--literal-pathspecs", "stash", "push", "--include-untracked",
                "-m", "wiki-agent: interrupted merge preparation outputs", "--", *names)
        _restore_eol_only(path, saved["files"])
    except Exception:
        # What is left is still a part of what was proven; its new fingerprint lets either retry go on.
        specs.update(spec["repo"], spec["id"], maintenance={**receipt, "outputs": outputs(path, repo)})
        raise
    specs.update(spec["repo"], spec["id"], maintenance=None)
    return True


def findings(repo: Path, path: Path) -> list[tuple[str, str]]:
    if repo_tools.is_hub(repo):
        # Machine wiring belongs to the original checkout, not a linked PR tree.
        return [f for f in repo_tools.hub_lint(repo, path, wiring=False) if f[0] != "모순(슬롯)"]
    return repo_tools.repo_lint(path, wiring=False)


def indexes(path: Path, repo: Path | None = None) -> list[str]:
    """The wiki indexes preparation publishes from `path`, a checkout of `repo`, rebuilt. A target
    repository commits them (forced: its `.wiki/` ignores them); the hub keeps them out of version
    control (`test_distribution`), so its merge preparation leaves them alone."""
    if repo_tools.is_hub(repo or path):
        return []
    published = set(git(path, "ls-files", "--cached", "-z").split("\0")) | changes(path)
    docs = [doc for doc in repo_tools.collect(path) if doc["path"] in published]
    if not docs and not (path / receipts.INDEXES[0]).exists():
        return []
    target = path / receipts.INDEXES[0]
    target.parent.mkdir(parents=True, exist_ok=True)
    architecture.write_changed(target, json.dumps({"docs": docs}, ensure_ascii=False))
    # Lint uses mtime even when checkout left a byte-identical listing older than its documents.
    os.utime(target)
    repo_tools.write_graph(path)
    return list(receipts.INDEXES)


def repair(path: Path, spec: dict, problems: list[tuple[str, str]]) -> None:
    if spec.get("implementation_environment", "local") != "local":
        raise ValueError("위키 lint 수정은 외부 구현자가 해야 한다 — " + json.dumps(problems, ensure_ascii=False))
    chat = work.spec_session(path, spec)
    prompt = ("The person clicked Merge. Fix these wiki lint findings on this PR branch. "
              "Edit only Markdown documents; preserve rules and their evidence. Do not edit code, "
              "commit, push, merge, delegate or start review. The server rebuilds the indexes, "
              "commits the maintenance and requests review afterwards. Explain what you fixed.\n\n"
              + json.dumps(problems, ensure_ascii=False))
    run = work.Run(chat)
    ended = threading.Event()

    def cancel():
        while not ended.wait(0.1):
            if runtime.stopping.is_set():
                run.halt.set()
            if run.halt.is_set():
                chat.stop(run.halt)
                return

    watcher = threading.Thread(target=cancel, daemon=True)
    watcher.start()
    final, failed = "", ""
    with query._lock:
        work._runs[str(path)] = run
    try:
        work.remember(path, "user", prompt, provider=deepseek.of(chat))
        work.feed.put({"kind": "started", "path": str(path), "turn": run.turn})
        for ev in chat.say(prompt, run.halt):
            run.put({"kind": ev.kind, "text": ev.text, "meta": ev.meta,
                     "session_id": chat.id, "parent_id": None})
            if ev.kind == "done":
                final = ev.text
            if ev.kind == "error" or (ev.kind == "done" and ev.meta.get("error")):
                failed = ev.text or "위키 수정 실패"
        if failed or not final.strip() or run.halt.is_set():
            raise ValueError(failed or "위키 수정이 완료되지 않았다")
    finally:
        ended.set()
        watcher.join()
        try:
            work.remember(path, "assistant", final, error=failed, steps=work.steps(run.events),
                          turn=run.turn, cell=chat.id, started_at=run.started_at, provider=deepseek.of(chat))
        finally:
            run.finish()
            work.feed.put({"kind": "work-record", "path": str(path)})


def preparation_state(repo: Path, path: Path, spec: dict, head: str, receipt: dict, identity: dict):
    local = git(path, "rev-parse", "HEAD")
    resumable = all(receipt.get(k) == v for k, v in identity.items()) and head in (
        receipt.get("source_head"), receipt.get("head"))
    if local != head and not (resumable and receipt.get("head") == local):
        raise ValueError("작업 폴더가 리뷰한 커밋에 있지 않다")
    saved = comparable(receipt.get("outputs"), repo, path)
    retry = resumable and receipt.get("state") == "interrupted" and saved == outputs(path, repo)
    if (specs.dirty(path) or resumable and receipt.get("state") == "interrupted") and not retry:
        raise ValueError("커밋하지 않은 변경이 있다 — 보존한 뒤 머지를 다시 요청하세요")
    flagged = hidden(path, (saved or {}).get("files", {}) if retry else {})
    branch = git(path, "branch", "--show-current")
    if branch and branch != specs.branch_of(spec):
        raise ValueError("작업 폴더가 PR 브랜치에 있지 않다")
    return local, resumable, flagged


def refresh_documents(repo: Path, path: Path, spec: dict, base: str) -> list[str]:
    specs.merge_progress(spec["repo"], spec["id"], "위키 색인·부채 기준선 새로 고치는 중")
    ratcheted = repo_tools.debt_tighten(repo, path)   # only lowers: what this PR shrank stays shrunk
    generated = indexes(path, repo) + ratcheted
    specs.merge_progress(spec["repo"], spec["id"], "위키 lint 확인 중")
    problems = findings(repo, path)
    if problems:
        specs.merge_progress(spec["repo"], spec["id"], "위키 lint 수정 중")
        repair(path, spec, problems)
        specs.merge_progress(spec["repo"], spec["id"], "수정한 위키 lint·색인 다시 확인 중")
        generated = indexes(path, repo) + ratcheted
        remaining = findings(repo, path)
        if remaining:
            raise ValueError("위키 lint 수정이 끝나지 않았다 — " + json.dumps(remaining, ensure_ascii=False))
    chosen = architecture.settings()
    if (path / ".omm").is_dir() and not chosen["omm_model"]:
        specs.merge_progress(spec["repo"], spec["id"], "구조 문서 새로 고침 모델을 고르지 않아 건너뛴다 — 설정에서 고른다")
    elif (path / ".omm").is_dir():
        specs.merge_progress(spec["repo"], spec["id"], "구조 문서 새로 고침 — PR 이 바꾼 부분 분석 중")
        try:
            if not architecture.changed(path, git(path, "merge-base", "HEAD", f"origin/{base}"),
                                        model=chosen["omm_model"], effort=chosen["omm_effort"], halt=runtime.stopping):
                specs.merge_progress(spec["repo"], spec["id"], "구조 문서 새로 고침 — 바뀔 것이 없다")
        except architecture.Invalid as exc:
            # A model that cannot honour the contract leaves the reviewed
            # documents as they are; it never holds the merge hostage.
            errorlog.record("architecture-refresh", exc, repo=spec["repo"], spec=spec["id"])
            specs.merge_progress(spec["repo"], spec["id"], f".omm 구조 문서는 그대로 둔다 — {exc}"[:300])
    return generated


def commit_documents(path: Path, spec: dict, head: str, generated: list[str]):
    if runtime.stopping.is_set():
        raise ValueError("서버 종료로 머지 준비가 중단됐다")
    if git(path, "rev-parse", "HEAD") != head:
        raise ValueError("위키 수정 중 커밋이 바뀌었다 — 새 리뷰가 필요하다")
    changed = changes(path)
    unexpected = [name for name in changed if name not in generated and not maintained(name)]
    if unexpected:
        raise ValueError("위키 수정이 코드까지 변경했다 — 머지 중단: " + ", ".join(sorted(unexpected)))
    if changed:
        git(path, "--literal-pathspecs", "add", "--", *sorted(changed))
    if generated:
        git(path, "--literal-pathspecs", "add", "-f", "--", *generated)
    if git(path, "diff", "--cached", "--name-only"):
        specs.merge_progress(spec["repo"], spec["id"], "위키·색인·구조 문서 커밋 중")
        git(path, "commit", "-m", "Refresh wiki and architecture before merge")
    prepared = git(path, "rev-parse", "HEAD")
    return prepared, changed


def prepare(repo: Path, path: Path, spec: dict, head: str, base: str) -> str:
    """Return the prepared head; persist a receipt before pushing for safe retry.

    The caller reserves this checkout. Only documents and known generated files
    can enter the maintenance commit; pre-existing edits are never included.
    """
    receipt = spec.get("maintenance") or {}
    identity = {"rev": spec["rev"], "base": base, "pr": spec["pr"]["number"]}
    local, resumable, flagged = preparation_state(repo, path, spec, head, receipt, identity)
    if resumable and receipt.get("state") in ("committed", "complete") and receipt.get("head") == local:
        if receipt["state"] == "committed":
            specs.merge_progress(spec["repo"], spec["id"], "같은 PR에 준비 커밋 다시 올리는 중")
            publish(path, spec)
            specs.update(spec["repo"], spec["id"], maintenance={**receipt, "state": "complete"})
        return local
    receipt = {**identity, "source_head": head, "head": head, "state": "preparing"}
    specs.update(spec["repo"], spec["id"], maintenance=receipt)
    try:
        if flagged:
            # Proven nobody's work, so the flags come off before any writer runs: status, `tighten`,
            # an interruption's saved outputs and `add` then all see what preparation writes there.
            # Inside the receipt's `try`, so a failure from here on saves outputs as they now look.
            for flag in ("--no-skip-worktree", "--no-assume-unchanged"):   # together, only the last applies
                git(path, "--literal-pathspecs", "update-index", flag, "--", *flagged)
        generated = refresh_documents(repo, path, spec, base)
        prepared, changed = commit_documents(path, spec, head, generated)
        receipt = {**receipt, "head": prepared, "state": "committed", "files": sorted(changed | set(generated))}
        specs.update(spec["repo"], spec["id"], maintenance=receipt)
    except Exception:
        # Normal stop/shutdown and failed tools retain exact output fingerprints.
        # A later click may retry them; changed files still need user preservation.
        specs.update(spec["repo"], spec["id"], maintenance={**receipt, "state": "interrupted", "outputs": outputs(path, repo)})
        raise
    if prepared != head:
        specs.merge_progress(spec["repo"], spec["id"], "같은 PR에 준비 커밋 올리는 중")
        publish(path, spec)
    specs.update(spec["repo"], spec["id"], maintenance={**receipt, "state": "complete"})
    return prepared
