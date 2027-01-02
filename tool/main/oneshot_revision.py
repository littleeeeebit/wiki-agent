"""An owner's whole checkout as a new, unverified OneShot revision of delivered work."""

import subprocess
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from common import worktree_home
from workspace import worktrees
from . import (oneshot, oneshot_build, oneshot_fix, oneshot_slice, oneshot_spec, oneshot_storage,
               oneshot_stop_policy, oneshot_tell, specs, work)
from .oneshot_rescue import active_turn, digest, dirty_snapshot, git
from .query import _lock as work_lock, hold

router = APIRouter()


class Revision(BaseModel):
    branch: str
    digest: str
    text: str = Field(min_length=1, max_length=oneshot_tell.MAX_TELL)


def _inspect(spec, root, branch):
    o, current = spec["oneshot"], oneshot_slice.current(spec)
    if (not current.get("stopped") or not current.get("head") or o.get("screen") or current.get("tell_pending")
            or current["stage"] not in ("tests", "build", "measure", "review") or active_turn(spec)["running"]
            or not oneshot_stop_policy.can_tell_design(current["stopped"]) or not oneshot_slice.merged(spec)):
        raise ValueError("진행 중인 작업이나 대기 중인 말이 없는 중지된 백엔드 조각이 필요합니다.")
    if not branch or not (row := next((w for w in worktrees(root, details=False) if w["branch"] == branch), None)):
        raise ValueError("같은 프로젝트에 열려 있는 작업트리의 브랜치 이름을 적어 주세요.")
    source, base = row["path"], current["head"]
    if source in (root, Path(spec["worktree"]).resolve()) or not oneshot_storage.child(root, source):
        raise ValueError("같은 프로젝트의 연결된 작업트리만 선택할 수 있습니다.")
    main = git(root, "rev-parse", "refs/heads/main")
    git(source, "merge-base", "--is-ancestor", main, base)
    git(source, "merge-base", "--is-ancestor", base, row["head"])
    if (oneshot_fix.checkout(specs.sh, root, current) != base or current.get("paused")
            or o.get("working") or o.get("inflight")):
        raise ValueError("원래 조각이 마지막으로 확인된 빌드 상태가 아닙니다.")
    entries, stamp = dirty_snapshot(source)
    if not stamp or any(e.startswith("??") for e in entries):
        raise ValueError("새 파일을 먼저 해당 브랜치에서 추적한 뒤 다시 확인하세요. 추적하지 않는 파일은 가져오지 않습니다.")
    changed = git(source, "diff", "--name-only", "--no-renames", "-z", base, "--").split("\0")
    pending = [e[3:] for e in entries]
    if not changed[0] and not pending:
        raise ValueError("현재 빌드 이후 통합할 변경이 없습니다.")
    plan = {"main": main, "run": o["run"], "current": current["id"], "base": base, "branch": branch, "head": row["head"],
            "files": [p for p in changed if p], "pending": pending,
            "slices": [s["id"] for s in oneshot_slice.merged(spec)]}
    plan["digest"] = digest([plan, stamp, o.get("source_exclusions"), o.get("design_head"), current["stopped"]])
    return source, plan


def _checkpoint(source, plan):
    if not plan["pending"]:
        return plan["head"]
    # A tree snapshot only. Nothing is stashed away, staged or committed in the owner's branch.
    snap = git(source, "stash", "create")
    if not snap or git(source, "rev-parse", f"{snap}^1") != plan["head"]:
        raise ValueError("검토한 작업트리와 저장할 내용이 다릅니다.")
    git(source, "diff", "--quiet", snap, "--")
    return git(source, "commit-tree", f"{snap}^{{tree}}", "-p", plan["head"], "-m",
               "Keep the complete owner draft for OneShot verification")


def _record(spec, root, plan, checkpoint):
    o, prior = spec["oneshot"], oneshot_slice.current(spec)
    parts, suite = oneshot_slice.merged(spec), oneshot_slice.screen_record(spec)
    if not prior.get("resume_slice"):
        parts = [*parts, prior]
        for key in ("contract", "cases", "review_cases"):
            suite[key] = list(suite[key])
            suite[key].extend(x for x in prior.get(key) or [] if x not in suite[key])
    target = oneshot_slice.find(spec, prior.get("slice") or prior["id"])
    fields = oneshot_fix.record(spec, root, plan["main"], target, "revision", "", [], prior["head"])
    fix = fields["fixes"][-1]
    branch = "oneshot-revision-" + fix["id"].lower()
    # A follow-up to a stopped fix continues to owe the original caller. Keep the old PR and its history intact.
    resume = prior.get("resume_slice") or prior["id"]
    fix.update(tests_head=checkpoint, branch=branch, worktree=str(worktree_home(root) / branch), title="프로젝트 변경 · " + plan["branch"],
               revision={**plan, "checkpoint": checkpoint, "ts": time.time()}, resume_slice=resume,
               stage="tests", status="stopped", stopped={"reason": "restart", "state": "tests",
               "detail": "변경을 보존했습니다. 설계와 검사를 다시 확인합니다."}, working=None, head=checkpoint,
               contract=suite["contract"], cases=suite["cases"], review_cases=suite["review_cases"],
               verify={k: oneshot_slice._union([s["verify"] for s in parts], k) for k in ("smoke", "measure")})
    for key in ("tests", "requirements", "modules"):
        fix[key] = oneshot_slice._union(parts, key)
    fix["revision"]["tests"] = {t["id"]: t["test_name"] for t in o["design"]["tests"] if t["id"] in fix["tests"]}
    if resume != prior["id"]:
        fields["fixes"] = [{**r, "superseded_by": fix["id"]} if r["id"] == prior["id"] else r
                           for r in fields["fixes"]]
    return fix, {"stage": "tests", "active_slice": fix["id"], "fixes": fields["fixes"], "auto_merge": None,
                 "slices": [{**s, "paused": fix["id"], "status": "paused"} if s["id"] == resume else s
                            for s in o["slices"]]}


@router.get("/api/oneshot/spec/{repo}/revision")
def preview(repo: str, branch: str):
    spec = oneshot_spec.displayed(oneshot_spec.spec_of(repo))
    try:
        return _inspect(spec, Path(specs.channels.repo_for(repo)), branch.strip())[1]
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/api/oneshot/spec/{repo}/revision")
def apply(repo: str, body: Revision):
    if not (text := body.text.strip()):
        raise HTTPException(400, "변경 목적을 적어 주세요.")
    with oneshot._lock:
        raw = oneshot_spec.spec_of(repo)
        spec, root = oneshot_spec.displayed(raw), Path(specs.channels.repo_for(repo))
        try:
            source, plan = _inspect(spec, root, body.branch)
            if plan["digest"] != body.digest:
                raise HTTPException(409, "검토한 변경이 달라졌습니다. 다시 확인하세요.")
            release = hold(work._busy, work_lock, str(source), "가져올 작업트리가 사용 중입니다.", kind="turn")
            try:
                checkpoint = _checkpoint(source, plan)
                if _inspect(spec, root, body.branch)[1] != plan or oneshot_spec.raw(repo) != raw:
                    raise HTTPException(409, "실행이나 작업트리가 바뀌었습니다. 다시 확인하세요.")
            finally:
                release()
            fix, fields = _record(raw, root, plan, checkpoint)
            tree = Path(fix["worktree"])
            if why := oneshot_build._materialize(fix, root, fix["branch"], tree, checkpoint):
                raise ValueError(why)
            if oneshot_fix.checkout(specs.sh, root, fix) != checkpoint:
                raise ValueError("확인한 커밋과 변경 작업트리가 다릅니다.")
            oneshot_spec.saved(repo, oneshot=fields)
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
            raise HTTPException(409, str(exc)) from exc
    with oneshot_slice.at(fix["id"]):
        return oneshot_tell.take(repo, text, contract=True)
