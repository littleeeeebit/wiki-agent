"""The maintenance app's `[문제 고치기]` intake (plan step 4): what the main app saw, read from its `raw/`.

Only the maintenance clone serves these routes. They read the main checkout named in `maintenance.json`
and never write there, so they work while the main app is stopped. The owner picks a repository, then a
task, then a time window; the context is the task's spec, its last work-log turns, and the rows of
`errors.jsonl` and the tail of `main.err.log` inside that window. The screen puts it into the problem
conversation, which writes the spec."""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException

from . import channels
from .channels import WIKI
from .verify_main import main_of

router = APIRouter()

TAIL = 2_000_000   # bytes read from the end of a log; a work log reaches tens of MB
LIMIT = 12_000     # characters of context, so the conversation's first message stays readable
TASKS = 40


def main_raw() -> Path:
    main = main_of(WIKI) if channels.MAINTENANCE else None
    if main is None:
        raise HTTPException(404, "유지보수 앱에서만 메인 기록을 읽는다")
    return main / "raw"


def tail_lines(path: Path) -> list[str]:
    """The file's last lines, without its first partial one when the read starts mid-file."""

    try:
        with path.open("rb") as f:
            size = f.seek(0, 2)
            f.seek(max(0, size - TAIL))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    return lines[1:] if size > TAIL else lines


def rows(path: Path, since: float) -> list[dict]:
    """Rows from `since` on. Work logs stamp seconds; `errors.jsonl` stamps ISO times with their zone."""

    out = []
    for line in tail_lines(path):
        try:
            row = json.loads(line)
            ts = row.get("ts") or 0
            try:
                at = float(ts)
            except ValueError:
                at = datetime.fromisoformat(ts).timestamp()
            if at >= since:
                out.append(row)
        except (ValueError, TypeError, AttributeError):
            continue
    return out


def spec_files(raw: Path, repo: str) -> list[Path]:
    folder = raw / "specs" / repo
    if repo != Path(repo).name or not folder.is_dir():
        raise HTTPException(404, f"메인에 {repo} 저장소 기록이 없다")
    return sorted((p for p in folder.glob("*.json") if p.stem != "eval-workbench"),
                  key=lambda p: p.stat().st_mtime, reverse=True)


def _active_slice(spec: dict) -> dict:
    o = spec.get("oneshot") or {}
    sid = o.get("active_slice") or ""
    if not sid:
        return {}
    for key in ("slices", "fixes"):
        for s in o.get(key) or []:
            if isinstance(s, dict) and s.get("id") == sid:
                return s
    return {}


def maintenance(spec: dict, *, preview=False) -> dict:
    o = spec.get("oneshot") or {}
    stop = _active_slice(spec).get("stopped") or o.get("stopped") or {}
    if stop.get("reason") != "maintenance":
        return {}
    fields = ("reason", "detail", "target", "server", "kind", "handoff_id")
    shown = {k: stop[k] for k in fields if k in stop}
    if preview and isinstance(shown.get("detail"), str):
        shown["detail"] = shown["detail"][:500]
    return {"oneshot": {"stopped": shown}}


@router.get("/api/intake/main")
def listing() -> dict:
    """Main's repositories, each with its most recently changed tasks."""

    raw = main_raw()
    repos = []
    for folder in sorted(p for p in (raw / "specs").glob("*") if p.is_dir()):
        tasks = []
        for path in spec_files(raw, folder.name)[:TASKS]:
            try:
                spec = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue   # a spec being written, or one a power loss zeroed: not offered
            tasks.append({"id": spec.get("id", path.stem), "state": spec.get("state", ""),
                          "goal": spec.get("goal", ""), "at": path.stat().st_mtime, **maintenance(spec, preview=True)})
        repos.append({"repo": folder.name, "tasks": tasks})
    return {"repos": repos}


def work_log(raw: Path, spec: dict) -> Path | None:
    """The task's work log as the main app names it (`work.record`), including sliced oneshot worktrees."""

    by_repo = raw / "work" / spec["repo"] / f"{spec['id']}.jsonl"
    if spec.get("workspace_mode") == "branch" or by_repo.is_file():
        return by_repo
    tree = _active_slice(spec).get("worktree") or spec.get("worktree")
    return raw / "work" / Path(tree).parent.name / f"{Path(tree).name}.jsonl" if tree else None


def _oneshot_summary(spec: dict) -> dict:
    o = spec.get("oneshot") or {}
    if not o:
        return {}
    active = _active_slice(spec)
    info = {}
    if active:
        info["active_slice"] = active.get("id")
        if active.get("working"):
            info["slice_working"] = active["working"]
        if active.get("stopped"):
            info["slice_stopped"] = active["stopped"]
    if o.get("stopped") and not active.get("stopped"):
        info["oneshot_stopped"] = o["stopped"]
    if r := o.get("research"):
        if r.get("error") or r.get("state") in ("failed", "stopped"):
            info["research"] = {k: r[k] for k in ("state", "error", "lane") if r.get(k)}
    return info


def _select_errors(found: list[dict], repo: str, task: str | None) -> list[dict]:
    """Keep repo-specific errors ahead of global noise (like periodic provider-usage failures)."""
    scoped = [r for r in found if r.get("repo") == repo and (not task or r.get("spec") in (None, task))]
    shared = [r for r in found if r.get("repo") is None and (not task or r.get("spec") in (None, task))]
    if len(scoped) >= 15:
        return scoped[-15:]
    keep = [*shared[-(15 - len(scoped)):], *scoped]
    return keep


def context(repo: str, task: str | None, minutes: int) -> str:
    raw = main_raw()
    limit = LIMIT
    since = time.time() - minutes * 60
    parts = [f"## 메인 앱 기록 — {repo}{' / ' + task if task else ''}, 최근 {minutes}분"]
    spec = None
    if task:
        path = raw / "specs" / repo / f"{task}.json"
        if task != Path(task).name or not path.is_file():
            raise HTTPException(404, f"메인에 {repo}/{task} 작업이 없다")
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise HTTPException(409, f"메인의 {repo}/{task} 명세를 읽지 못했다 — {exc}") from exc
        summary = {k: spec[k] for k in ("id", "state", "goal", "done", "stopped", "fault") if spec.get(k)}
        summary.update(_oneshot_summary(spec))
        handoff = maintenance(spec)
        if handoff:
            # Keep the full handoff ahead of the bounded task and log excerpts.
            limit += len(json.dumps(handoff, ensure_ascii=False, indent=1))
        parts.append("### 명세\n" + json.dumps({**handoff, **summary}, ensure_ascii=False, indent=1))
        log = work_log(raw, spec)
        turns = [r for r in rows(log, since) if r.get("role") in ("user", "assistant")] if log else []
        if turns:
            parts.append("### 작업 기록 (마지막 턴들)\n" + "\n".join(
                f"- {r['role']}{' · 오류 ' + r['error'] if r.get('error') else ''}: {str(r.get('text', ''))[:600]}"
                for r in turns[-8:]))
    errors = _select_errors(rows(raw / "errors.jsonl", since), repo, task)
    if errors:
        parts.append("### errors.jsonl\n" + "\n".join(
            f"- {r.get('source', '')} {r.get('type', '')}: {str(r.get('error', ''))[:300]}" for r in errors))
    err = raw / "main.err.log"
    if err.is_file() and err.stat().st_mtime >= since and (lines := tail_lines(err)[-40:]):
        parts.append("### main.err.log (끝)\n```\n" + "\n".join(lines) + "\n```")
    if len(parts) == (2 if spec else 1):
        parts.append("이 시간 범위에 남은 오류나 작업 기록이 없다.")
    text = "\n\n".join(parts)
    return text if len(text) <= limit else text[:limit] + "\n…(잘림)"


@router.get("/api/intake/main/context")
def main_context(repo: str, task: str | None = None, minutes: int = 60) -> dict:
    return {"text": context(repo, task or None, max(5, min(minutes, 7 * 24 * 60)))}
