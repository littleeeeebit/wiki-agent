"""oneshot step 12: pull request #1, the backend's draft, opened once its build passes.

`docs/plans/oneshot/12-review-converges-on-measurement.md` is the design, and
`docs/plans/oneshot/26-pipeline-pr-slices.md` ("Slice-scoped pull request metadata") scopes what it publishes: a
Korean title of at most 80 characters naming the active slice and its outcome, and a body of four sections
carrying the requirement ids alone — the requirement text and the API stay in the committed design files. The
built HEAD is pushed and the run's pull request opened as a draft (`published`), or found and its title and body
brought up to date with both `--title` and `--body-file`. The measurement (`oneshot_measure`) runs on the HEAD it
shows, its approval is commented there, and the final stage makes it ready.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from fastapi import HTTPException

from . import oneshot, oneshot_budget_view, oneshot_slice, oneshot_spec, prerequisite_review, specs, work
from .oneshot_measurement_evidence import (measured, owner_approval, pre_passes, pre_problem,
                                           reusable_measurement, zero_diff, zero_diff_fix, zero_diff_fix_skips_measure)

TITLE_LIMIT = 80       # the draft pull request's title, Korean, never the raw goal cut wherever it lands
MAX_IDS = 240          # characters of requirement ids on one line: the body stays bounded however many there are
MAX_ROWS = 24          # module and ruling lines: the body has four sections and no requirement dump
KEEPS = {"review": "리뷰어 쪽", "build": "빌더 쪽", "owner": "주인이 직접 정함"}


def flat(text) -> str:
    """`text` with its whitespace collapsed onto one line."""

    return " ".join(str(text or "").split())


def cut(text, limit: int) -> str:
    """`text` in at most `limit` characters, cut at a word when one is near the end, ending `…` when cut."""

    clean = flat(text)
    if len(clean) <= limit:
        return clean
    if limit < 2:
        return clean[:limit]
    head = clean[:limit - 1]
    if limit >= 8 and (space := head.rfind(" ")) > limit // 3:
        head = head[:space]
    return head.rstrip() + "…"


def slice_name(s: dict) -> str:
    """The slice as the body and title name it: `S2 · 달별 목록`, or its id alone when it has no title."""

    about = flat(s.get("title"))
    return f"{s['id']} · {about}" if about else str(s["id"])


def title(spec: dict) -> str:
    """The draft pull request's title: Korean, at most `TITLE_LIMIT` characters, naming the active slice's id and
    title (`원샷 S2 · 영상 분리와 배경 복구`), or the run's own area and outcome (its restated request) when it has
    no slices. Never the raw `spec.goal` cut wherever it lands."""

    s = oneshot_slice.current(spec)
    if s:
        said = slice_name(s)
    else:
        about = flat((spec["oneshot"].get("intent") or {}).get("restated")) or flat(spec.get("goal"))
        said = f"백엔드 · {about}" if about else "백엔드"
    return cut(f"원샷 {said}", TITLE_LIMIT)


def ids(names: list[str]) -> str:
    """`names` joined by `, `, cut with how many stood off the line so a long list never grows the body."""

    text = ", ".join(names)
    if len(text) <= MAX_IDS:
        return text
    kept, used = [], 0
    for name in names:
        if used + len(name) + 2 > MAX_IDS - 16:
            break
        kept.append(name)
        used += len(name) + 2
    return f"{', '.join(kept)} … 외 {len(names) - len(kept)}개"


def reaches(item: dict, under: dict) -> list[str]:
    """The requirement ids `item` reaches through `depends_on`, transitivity included, in id order."""

    out, todo = set(), [str(d) for d in item.get("depends_on") or [] if str(d).startswith("R")]
    while todo:
        if (r := todo.pop()) not in out:
            out.add(r)
            todo += [d for d in under.get(r, []) if d.startswith("R")]
    return sorted(out, key=lambda r: (len(r), r))


def design_items(design: dict) -> dict:
    """Every design item by its id, across the blocks."""

    return {it["id"]: it for items in design.values() if isinstance(items, list)
            for it in items if isinstance(it, dict) and it.get("id")}


def run_modules(design: dict) -> list[str]:
    """The run's own module ids for an unsliced body: its core's `M…` modules, else a web app's `P…` API rows."""

    for kind in ("modules", "api"):
        found = [it["id"] for it in design.get(kind) or [] if isinstance(it, dict) and it.get("id")]
        if found:
            return found
    return []


def module_line(name: str, item: dict | None, needs: list[str], under: dict) -> str:
    """One module's line: `- M4 video separation — R33, R47`, the requirement ids alone."""

    item = item or {}
    required = reaches(item, under) or needs
    label = flat(item.get("name") or item.get("does") or item.get("path") or item.get("what"))
    return f"- {name}" + (f" {label}" if label else "") + (f" — {ids(required)}" if required else "")


def mine(spec: dict, s: dict, design: dict) -> tuple[list[str], list[str]]:
    """The module ids the body lists and the requirement ids it names: the slice's own, or the run's design's."""

    if s:
        return [str(i) for i in s.get("modules") or []], [str(r) for r in s.get("requirements") or []]
    return run_modules(design), []


def no_modules(spec: dict, s: dict, needs: list[str]) -> list[str]:
    """The requirement ids alone when the body has no module lines: the slice's, or the run's own."""

    only = needs if s else [str(r["id"]) for r in spec.get("requirements") or [] if isinstance(r, dict) and r.get("id")]
    return [f"- 요구: {ids(only)}"] if only else ["- 없음"]


def module_lines(spec: dict) -> list[str]:
    """`## 맡은 모듈과 요구`: one line per module the slice owns, `- M4 video separation — R33, R47`, naming the
    requirement ids alone; the run's own modules for an unsliced run. Without modules, its requirement ids alone."""

    o, s = spec["oneshot"], oneshot_slice.current(spec)
    design = o.get("design") or {}
    by_id = design_items(design)
    under = {str(r["id"]): [str(d) for d in r.get("depends_on") or []]
             for r in spec.get("requirements") or [] if isinstance(r, dict) and r.get("id")}
    names, needs = mine(spec, s, design)
    lines = [module_line(name, by_id.get(name), needs, under) for name in names[:MAX_ROWS]]
    if len(names) > MAX_ROWS:
        lines.append(f"- … 외 {len(names) - MAX_ROWS}개")
    return lines or no_modules(spec, s, needs)


def measure_line(spec: dict, head: str) -> str:
    """`- 실측: m12 승인 (<head 앞 12자>)` for the approved measurement of this head; a slice whose `verify.measure`
    is an explicit empty list runs none, and says so."""

    if not oneshot_slice.verifying(spec):
        return "- 실측: 없음 — 게이트와 스모크만 확인한다"
    o = oneshot_slice.reading(spec)
    current = measured(o, head)
    if not current:
        return "- 실측: 아직 없음"
    owner = owner_approval(o)
    if current is owner:
        return f"- 실측: m{current.get('n', '?')} 승인 ({head[:12]})"
    return (f"- 실측: m{current.get('n', '?')} 자동 통과 ({head[:12]}) · "
            f"m{owner.get('n', '?')} 주인 승인 ({owner['head'][:12]})")


def check_lines(spec: dict, head: str) -> list[str]:
    """`## 검사와 실측`: the gate passed on the built head with the slice's contract count and the merged slices'
    regression count, the smoke stages the slice declares, and the measurement of that head."""

    seen, s = oneshot_slice.reading(spec), oneshot_slice.current(spec)
    if s and (spec["oneshot"].get("rescue") or {}).get("core") == s["id"] and not (s.get("gate") or {}).get("passed"):
        head = ""
    merged = sum(len(m.get("contract") or []) for m in oneshot_slice.merged(spec))
    tail = f"조각 계약 {len(seen.get('contract') or [])}개" + (f", 머지된 조각의 계약 {merged}개 회귀" if merged else "")
    lines = [f"- 게이트 통과: {str(head)[:12]} ({tail})" if head else "- 게이트: 아직 통과 전"]
    smoke = [str(x) for x in ((s.get("verify") or {}).get("smoke") or [])] if s else []
    if smoke:
        lines.append(f"- 스모크: {', '.join(smoke)} " + ("통과" if head else "아직"))
    lines.append(measure_line(spec, head))
    return lines


def _ruling_rows(spec: dict):
    for key, ruling in (oneshot_slice.field(spec, "rulings") or {}).items():
        if isinstance(ruling, dict):
            yield ruling.get("area") or key, KEEPS.get(ruling.get("keep"), ruling.get("keep")), ruling.get("note")
    for key, files in (oneshot_slice.field(spec, "fake_rulings") or {}).items():
        for path, ruling in files.items():
            yield ruling.get("area") or key, f"`{cut(path, 240)}`의 가짜 검사 유지", ruling.get("note")


def blocked_lines(spec: dict) -> list[str]:
    """`## 막힌 것과 주인 결정`: the stop the slice waits on, the conflicts still waiting for the owner, and the
    rulings the owner already gave. `- 없음` when there is nothing."""

    out = []
    stopped = oneshot_slice.field(spec, "stopped") or {}
    if stopped.get("detail") or stopped.get("reason"):
        out.append("- 멈춤: " + cut(stopped.get("detail") or stopped.get("reason"), 300))
    conflicts = oneshot_slice.field(spec, "conflicts") or []
    if conflicts:
        areas = [str(c.get("area") or c.get("key") or "") for c in conflicts if isinstance(c, dict)]
        out.append("- 주인 결정 대기: " + cut(", ".join(areas) or "정해지지 않음", 300))
    rulings = list(_ruling_rows(spec))
    for area, decision, note in rulings[:MAX_ROWS]:
        out.append(f"- 주인 결정 `{area}`: {decision}" + (f" — {cut(note, 200)}" if note else ""))
    if len(rulings) > MAX_ROWS:
        out.append(f"- … 외 {len(rulings) - MAX_ROWS}개")
    return out or ["- 없음"]


def design_line(o: dict) -> str:
    """Where the full requirement text and the API stay, named by path on the body's first line; empty for a
    record whose design was never saved (a run before S3)."""

    if not o.get("design"):
        return ""
    return " — 설계와 API: " + ", ".join(f"`{f}`" for f in oneshot_spec.design_files(o))


def body(spec: dict, head: str) -> str:
    """The draft's body: four sections and no requirement dump — the active slice's line naming the committed
    design files, its modules and requirement ids, the latest gate and measurement, and what blocks it or the
    owner ruled."""

    o, s = spec["oneshot"], oneshot_slice.current(spec)
    said = slice_name(s) if s else "원샷 백엔드"
    return "\n".join([
        "## 이 조각이 하는 일", said + design_line(o), "",
        "## 맡은 모듈과 요구", *module_lines(spec), "",
        "## 검사와 실측", *check_lines(spec, head), "",
        "## 막힌 것과 주인 결정", *blocked_lines(spec)])


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def unready(spec: dict, path: Path, halt=None) -> str:
    """Why the branch may not be pushed now, or empty: once PR #1 exists, a push goes up only while that draft is
    the branch's open pull request, since a push moves whichever one is open on it. The lookup at the pull request
    write checks the number again, for a draft closed while the push ran. A pull request open on the branch that
    is ready (marked by the owner, or made ready by a run whose `done` was lost) is made a draft again first: a
    head not yet checked never goes up on a ready one. The active slice's own pull request for a sliced run."""

    if why := oneshot_spec.exclusions.refusal(path, spec):
        return why
    s = oneshot_slice.current(spec)
    n = ((s.get("pr") if s else spec["oneshot"].get("pr1")) or {}).get("number")
    screen = (spec["oneshot"].get("screen") or {}).get("branch") if not s else ""
    branch = (s.get("branch") if s else "") or screen or specs.branch_of(spec)
    try:   # the draft's own base (`specs.own_base`), read off GitHub only for a record without one
        base = specs.base_of(spec, path)
        if base.returncode or not base.stdout.strip():
            return f"기본 브랜치를 모른다 — {specs.said(base)}"
        if found := specs.existing_pr(path, branch, base.stdout.strip(), n):
            return drafted(path, found[0], halt)
    except (RuntimeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:   # every one a stop with its reason
        return str(exc) if type(exc) is RuntimeError else f"PR 을 확인하지 못했다 — {type(exc).__name__}: {exc}"
    return ""


def drafted(path: Path, n: int, halt=None) -> str:
    """Pull request `n` read off GitHub and made a draft again if it is ready, then read back: "" once GitHub says
    it is a draft, else why not (a stop set while it was read changes nothing)."""

    def draft() -> bool:
        seen = specs.sh(["gh", "pr", "view", str(n), "--json", "isDraft"], path, 60)
        if seen.returncode:
            raise ValueError(specs.said(seen))
        return bool(json.loads(seen.stdout).get("isDraft"))

    try:
        if draft():
            return ""
        if halt is not None and halt.is_set():   # a Stop while it was read: nothing on GitHub changes after it
            return "사람이 멈춤 — PR 을 바꾸지 않았다"
        undo = specs.sh(["gh", "pr", "ready", str(n), "--undo"], path, 60)
        if undo.returncode or not draft():
            return f"PR #{n} 을 초안으로 되돌리지 못했다 — {specs.said(undo) if undo.returncode else '아직 준비 완료다'}"
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return f"PR #{n} 이 초안인지 확인하지 못했다 — {type(exc).__name__}: {exc}"
    return ""


def saved_pr(repo: str, slice_id: str, pr: dict) -> None:
    """`pr` on the slice's record named `slice_id`, or on the run's `pr1` for an unsliced run: a sliced record
    keeps its own pull request and never the monolith's `pr1`. The record is read again under the lock, so a slice
    that changed while GitHub was being written (another slice's status, this slice's head or stop) keeps its
    fields: only the slice's own `pr` is written."""

    with oneshot._lock:
        if not slice_id:
            oneshot_spec.saved(repo, oneshot={"pr1": pr})
            return
        with oneshot_slice.at(slice_id):
            oneshot_spec.saved(repo, oneshot={"pr": pr})


def _rollback_lease(path: Path, branch: str, prior: str, seen: dict) -> list[str]:
    """Only replace the draft's exact rejected commit, even if the remote moves during publication."""
    if not prior or prior == seen["built_head"] or branch in ("main", "master"):
        return []
    if not any(m.get("head") == prior and m.get("rolled_back_to") for m in seen.get("measures") or []):
        try:
            ref = specs.sh(["git", "show-ref", "--verify", "--hash", f"refs/oneshot/rejected/{prior}"], path)
        except (OSError, subprocess.TimeoutExpired):
            return []
        if ref.returncode or ref.stdout.strip() != prior:
            return []
    return [f"--force-with-lease=refs/heads/{branch}:{prior}"]


def published(repo: str) -> dict:
    """The built HEAD pushed, and the run's pull request opened as a draft, or found and its title and body brought
    up to date; `ValueError` says why not. The final stage reuses it (`specs.pull_request` finds it) and makes it
    ready. The active slice's own branch, worktree, head and pull request record for a sliced run."""

    spec = oneshot_spec.spec_of(repo)
    s = oneshot_slice.current(spec)
    path = Path(s.get("worktree") or spec["worktree"])
    branch = s.get("branch") or specs.branch_of(spec)
    last = (s.get("pr") if s else spec["oneshot"].get("pr1")) or {}
    seen = oneshot_slice.reading(spec)
    head = seen.get("built_head")
    if not head:
        raise ValueError("빌드를 통과한 HEAD 가 없다 — 빌드 검사를 통과한 뒤에 올린다")
    if why := unready(spec, path):
        raise ValueError(why)
    lease = _rollback_lease(path, branch, last.get("head") or "", seen)
    pushed = prerequisite_review.push(path, spec, ["git", "push", *lease, "-u", "origin", f"{head}:refs/heads/{branch}"])
    if pushed.returncode:
        raise ValueError(f"push 실패 — {specs.said(pushed)}")
    base = specs.base_of(spec, path)
    if base.returncode or not base.stdout.strip():
        raise ValueError(f"기본 브랜치를 모른다 — {specs.said(base)}")
    base = base.stdout.strip()
    wanted, text = title(spec), body(spec, head)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as fh:
        fh.write(text)
    try:
        # `RuntimeError` when GitHub cannot be read, or a repair's draft is not the one measured and reviewed
        found = specs.existing_pr(path, branch, base, last.get("number"))
        if found and (last.get("title"), last.get("body_sha")) != (wanted, sha(text)):
            done = specs.sh(["gh", "pr", "edit", str(found[0]), "--title", wanted, "--body-file", fh.name], path, 120)
            if done.returncode:
                raise ValueError(f"PR #{found[0]} 의 설명을 고치지 못했다 — {specs.said(done)}")
        elif not found:
            done = specs.sh(["gh", "pr", "create", "--draft", "--base", base, "--head", branch, "--title", wanted,
                             "--body-file", fh.name], path, 120)
            if m := re.search(r"/pull/(\d+)", done.stdout or ""):
                found = (int(m[1]), done.stdout.strip().splitlines()[-1])
            else:
                found = specs.existing_pr(path, branch, base)   # a create whose reply was lost
        if not found:
            raise ValueError(f"PR 을 만들지 못했다 — {specs.said(done)}")
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"PR 을 만들거나 고치지 못했다 — {exc}") from None
    finally:
        os.unlink(fh.name)
    pr = {"number": found[0], "url": found[1], "branch": branch, "base": base, "head": head,
          "title": wanted, "body_sha": sha(text)}
    saved_pr(repo, s.get("id") or "", pr)
    handoff_pr(spec, s, path, pr)
    return pr


def handoff_pr(spec, s, path, pr):
    rescue = spec["oneshot"].get("rescue") or {}
    if not s or s["id"] != rescue.get("core") or not rescue.get("close_pr1"):
        return
    legacy = rescue["monolith"].get("pr1")
    if not legacy or rescue.get("pr1_closed") or rescue.get("pr1_close_error"):
        return
    number = legacy.get("number") if isinstance(legacy, dict) else legacy
    message = (f"백엔드 작업을 조각으로 나누어 [S1 초안 PR]({pr['url']})에서 이어갑니다. "
               "기존 oneshot-initial 브랜치와 작업 기록은 그대로 보존합니다.")
    try:
        if not isinstance(number, int) or number <= 0 or number == pr["number"]:
            raise ValueError("기존 PR 번호를 확인하세요.")
        specs.existing_pr(path, oneshot.BRANCH, "main", number)
        for command in (["comment", str(number), "--body", message], ["close", str(number)]):
            done = specs.sh(["gh", "pr", *command], path, 60)
            if done.returncode:
                raise ValueError(specs.said(done))
        result = {"pr1_closed": True}
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        result = {"pr1_close_error": f"기존 PR #{number} 인계를 마치지 못했습니다 — {exc}"}
    oneshot_spec.saved(spec["repo"], oneshot={"rescue": {**rescue, **result}})


def begin(repo: str) -> None:
    """After the build passed: the HEAD goes up to pull request #1, then the server measures it by itself."""

    try:
        oneshot.start_worker(oneshot_spec.store(repo), "publish", publish, (repo,), {})
    except HTTPException:
        oneshot_spec.store(repo).stop("restart", "서버가 꺼지는 중이라 PR #1 을 올리지 못했다")


def retest_plan(spec, chapter_id, measure):
    stages = measure.stages
    o = spec["oneshot"]
    tree, head = Path(spec["worktree"]), o["built_head"]
    plan = measure.planned(tree, spec, head)
    if not any(r["id"] == chapter_id and r.get("stage_command") for r in plan.get("chapters", [])):
        return None
    measure.require_inputs(spec, plan)
    env, _ = measure.env_of(spec, plan)
    keys = stages.keys(specs.tracked_blobs(tree, head), plan, o, env)
    folder = oneshot_spec.store(spec["repo"]).folder
    if stages.prepare(plan, folder, keys, chapter_id, manual=True, prune_cache=False).get("target"):
        return plan
    return None


def feedback_state(repo, mend):
    """Under the run lock, give queued work priority over a stage retest."""
    if oneshot.diverted(oneshot_spec.store(repo), "measure"):
        return None, None
    spec = oneshot_spec.spec_of(repo)
    o = oneshot_slice.reading(spec)
    if o.get("stage") != "measure" or o.get("working") or o.get("stopped"):
        return None, None
    if pending := o.get("defects_pending"):
        case = next((d for d in reversed(pending) if d.get("source") == "dev_ui"), None)
        repair = {"source": "dev_ui", "chapter_id": case.get("chapter_id")} if case else None
        oneshot_spec.saved(repo, oneshot={"dev_ui_repair": repair})
        return None, mend(repo)
    return spec, None


def after_feedback(repo, label, measure):
    with oneshot._lock:
        spec, then = feedback_state(repo, measure.oneshot_tell.mend)
        if spec:
            o = oneshot_slice.reading(spec)
            if not (repair := o.get("dev_ui_repair")):
                return
            head, chapter_id = o["built_head"], repair.get("chapter_id")
            inputs = o.get("measure_given"), o.get("smoke_revision")
            oneshot_spec.saved(repo, oneshot={"dev_ui_repair": None})
    if not spec:
        return then and then()

    plan = None
    with contextlib.suppress(OSError, ValueError, KeyError, HTTPException):
        if chapter_id:
            plan = retest_plan(spec, chapter_id, measure)
    with oneshot._lock:
        spec, then = feedback_state(repo, measure.oneshot_tell.mend)
        if spec:
            o = oneshot_slice.reading(spec)
            if o.get("built_head") != head or o.get("dev_ui_repair"):
                return
            if inputs != (o.get("measure_given"), o.get("smoke_revision")):
                plan = None
            if plan:
                try:
                    measure.launch(repo, spec, plan, chapter_id=chapter_id)
                except HTTPException:
                    plan = None
    if not spec:
        return then and then()
    if plan:
        work.notice(f"{label} · {chapter_id} 단독 재검증 시작", f"{repo} · 수정한 단계만 단독 테스트합니다")
    else:
        work.notice(f"{label} · 수정 완료 (개발자 점검 대기)",
                    f"{repo} · 개발자 점검 창에서 확인하거나 원하는 단계를 테스트하세요")


def _try_reuse_measurement(repo: str, spec: dict, tree: Path, head: str) -> bool:
    if measured(oneshot_slice.reading(spec), head):
        return not pre_problem(spec, oneshot_spec.store(repo).folder)
    reused = reusable_measurement(spec, tree, head)
    if not reused or pre_problem(spec, oneshot_spec.store(repo).folder):
        return False
    m, rec, app = reused
    runs = list(oneshot_slice.reading(spec).get("measures") or [])
    reused_from = {"slice": m["id"], "head": m["head"],
                   "commit": (m.get("merge") or {}).get("commit") or "", "n": rec.get("n")}
    inherited = {
        "n": len(runs) + 1, "head": head, "ts": time.time(), "mode": "auto", "status": "passed",
        "reused_from": reused_from, "metrics": list(rec.get("metrics") or []),
        **({"timings": rec["timings"]} if rec.get("timings") else {}),
        "notes": f"{m['id']} m{rec.get('n', '?')} 승인 기록 재사용 (프로덕션 코드 변경 없음)",
        "owner": {**(app.get("owner") or {}), "approve": True, "reused_from": reused_from},
    }
    oneshot_spec.saved(repo, oneshot={"measures": [*runs, inherited]})
    return True


def _publish_label(s: dict, pr: dict | None) -> str:
    if not pr and s.get("resume_slice"):
        return f"수정 조각 {s['id']} · 변경 없음"
    return f"PR #{pr['number']} 초안" if pr else f"조각 {s['id']} · 변경 없음(이미 본선 반영)"


def _already_landed(spec: dict) -> bool:
    s = oneshot_slice.current(spec)
    if not s or not (s.get("worktree") or spec.get("worktree")):
        return False
    head = oneshot_slice.reading(spec).get("built_head") or ""
    tree = Path(s.get("worktree") or spec["worktree"])
    if s.get("resume_slice"):
        return zero_diff_fix(spec, tree, head)
    return zero_diff(tree, s.get("slice_base") or "", head)


def publish(repo: str) -> None:
    spec = oneshot_spec.spec_of(repo)
    s = oneshot_slice.current(spec)
    head = oneshot_slice.reading(spec).get("built_head") or ""
    tree = Path(s.get("worktree") or spec["worktree"])
    pr = None
    local = s.get("revision")
    if not local and not _already_landed(spec):
        try:
            pr = published(repo)
        except ValueError as exc:
            if s.get("resume_slice"):
                oneshot_spec.store(repo).stop("fix-publish", f"수정 PR 발행 실패 — {exc}")
            else:
                oneshot_spec.store(repo).stop("measure", f"PR #1 을 올리지 못했다 — {exc} — [실측 시작]을 누르면 다시 올린다")
            return
    with oneshot._lock:
        if oneshot_spec.pause_worker(oneshot_spec.store(repo)):
            return
        spec = oneshot_spec.saved(repo, oneshot={"working": None})
    label = "로컬 변경 · 실측과 리뷰 승인 후 게시" if local else _publish_label(s, pr)
    if (not oneshot_slice.verifying(spec) or zero_diff_fix_skips_measure(spec, tree, head)
            or _try_reuse_measurement(repo, spec, tree, head)):
        oneshot_spec.saved(repo, oneshot={"stage": "review", "working": None, "stopped": None})
        oneshot_spec.ENTRIES.get("review", lambda r: None)(repo)   # `oneshot_review.begin`, registered there
        work.notice(f"{label} · 리뷰를 시작한다", f"{repo} · 게이트와 스모크 또는 기존 승인 기록으로 확인한다")
        return
    if not local and pr is None and (head != oneshot_slice.reading(spec).get("built_head") or not _already_landed(spec)):
        oneshot_spec.store(repo).stop("measure", "실측이 필요한데 변경 사항이 없어 PR 을 만들 수 없다")
        return
    from . import oneshot_measure   # it imports this module
    if not s.get("resume_slice") and oneshot_slice.reading(spec).get("dev_ui_repair"):
        return after_feedback(repo, label, oneshot_measure)
    if why := oneshot_budget_view.problem(spec, None):
        oneshot_spec.store(repo).stop("budget", why)
        work.notice(f"{label} · 견적서 승인 대기", f"{repo} · {why}")
        return
    try:   # the server measures by itself at once (plan 13): the owner is called once a machine has nothing to find
        oneshot_measure.start(repo, oneshot_measure.Start(head=oneshot_slice.reading(spec).get("built_head")))
    except HTTPException as exc:   # an input not given yet, or the run moved on: the owner's `[실측 시작]` starts it
        if exc.status_code == 409 and "견적서" in str(exc.detail):
            oneshot_spec.store(repo).stop("budget", str(exc.detail))
            work.notice(f"{label} · 견적서 승인 대기", f"{repo} · {exc.detail}")
            return
        work.notice(f"{label} · 실측을 기다린다", f"{repo} · {exc.detail} — 입력을 넣고 [실측 시작]을 누른다")


def commented(spec: dict, record: dict) -> str:
    """The approved measurement as a comment on pull request #1, so the review's record is the PR's; why it could
    not be posted, or empty. The run goes on either way: the record is the spec's, the comment its copy."""

    s = oneshot_slice.current(spec)
    pr = (s.get("pr") if s else spec["oneshot"].get("pr1")) or None
    if not pr:
        return "" if _already_landed(spec) else "PR #1 이 없다"
    if pr.get("head") != record["head"] or oneshot_slice.reading(spec).get("built_head") != record["head"]:
        return f"PR #1 이 승인한 HEAD `{record['head'][:12]}` 를 보이지 않는다 — 실측 기록은 원샷 화면에만 있다"
    rows = [f"| {m['what']} | {m['value']}{m['unit']} | {m['pass']['op']} {m['pass']['value']} | {'통과' if m['ok'] else '실패'} |"
            for m in record.get("metrics") or []]
    text = "\n".join([f"## 실측 {record['n']} · `{record['head'][:12]}` · 주인 승인", "",
                      "| 측정 | 값 | 기준 | 결과 |", "| --- | --- | --- | --- |", *rows, "",
                      f"주인 메모: {record['owner']['note'] or '(없음)'}", "",
                      f"스크립트 메모: {record.get('notes') or '(없음)'}"])
    if evidence := pre_passes(oneshot_slice.reading(spec), record["head"]):
        text += "\n\n## 사전 측정 평가\n\n```json\n" + json.dumps(evidence, ensure_ascii=False) + "\n```"
    body = None
    try:   # GitHub's own head, read just before: a push from elsewhere since PR #1 was published is not approved
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".md", delete=False) as fh:
            body = fh.name   # a failed write is a failed comment too: the review starts all the same
            fh.write(text)
        now = specs.sh(["gh", "pr", "view", str(pr["number"]), "--json", "headRefOid", "-q", ".headRefOid"],
                       Path(spec["worktree"]), 60)
        if now.returncode or now.stdout.strip() != record["head"]:
            return f"PR #{pr['number']} 이 지금 승인한 HEAD `{record['head'][:12]}` 를 보이지 않는다 — {specs.said(now)}"
        done = specs.sh(["gh", "pr", "comment", str(pr["number"]), "--body-file", body], Path(spec["worktree"]), 60)
        return f"PR #{pr['number']} 에 실측 기록을 달지 못했다 — {specs.said(done)}" if done.returncode else ""
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"PR #{pr['number']} 에 실측 기록을 달지 못했다 — {type(exc).__name__}: {exc}"
    finally:
        with contextlib.suppress(OSError):   # a temporary file left behind is no failed comment
            body and os.unlink(body)
