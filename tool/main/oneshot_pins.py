"""Contract pins shared by build verification and the turn-end routing hook.

`docs/plans/oneshot/26-pipeline-pr-slices.md` ("Slice-scoped review, pins and prompts") scopes them to the active
slice: its `tests_head` and its own contract files, never the whole run's list. A merged slice's contract files
live on `main` and run as ordinary regression checks there (`regression`), so a change to one is no pin conflict
of the slice being built — that route is the cross-slice one.
"""

import re
import subprocess
import time
from functools import cache
from pathlib import Path

from common import errorlog

from . import oneshot_slice, refactor_run, specs
from .oneshot_profile import turn_stage

MANIFEST = "setup-manifest.json"


def retirement(o):
    s = oneshot_slice.current({"oneshot": o})
    if s and s in (o.get("slices") or []) and not s.get("revision") and not s.get("resume_slice"):
        for action in reversed(o.get("told") or []):
            pin = action.get("inherited_pin") or {}
            if (pin.get("retire_sha256") and pin.get("path") == MANIFEST and pin.get("slice") == s["id"]
                    and pin.get("run") and pin["run"] == o.get("run") and pin.get("tests_head")
                    and (MANIFEST in (s.get("contract") or []) or pin["tests_head"] != s.get("tests_head"))):
                return pin
    return None


def exact_file(path, pin, *, anchors=()):
    from .oneshot_chapter_engine import safe_file
    name = pin["path"]
    if not safe_file(path, name):
        return False
    entry = f"{pin['mode']} blob {pin['after']}\t{name}\0"
    checks = [(["ls-tree", "-z", ref], entry) for ref in dict.fromkeys((*anchors, "HEAD"))]
    checks.extend([(["hash-object"], pin["after"]), (["status", "--porcelain"], "")])
    for args, expected in checks:
        done = specs.sh(["git", "--literal-pathspecs", *args, "--", name], path)
        if done.returncode or done.stdout.rstrip("\r\n") != expected:
            return False
    return True


def retirement_problem(path, o, pin):
    s = oneshot_slice.current({"oneshot": o})
    design, tests = o.get("design_head") or "", s.get("tests_head") or ""
    problem = f"승인한 모델 제거의 기준 또는 파일이 달라졌습니다 — {MANIFEST}"
    if pin["base"] != s.get("slice_base") or not all(
            re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", ref) for ref in (design, tests)):
        return problem
    def ancestor(before, after):
        return not specs.sh(["git", "merge-base", "--is-ancestor", before, after], path).returncode

    # The original anchors predate the removal. Every replacement must carry it on the current history.
    anchors = {ref for ref, original in ((design, pin["design_head"]), (tests, pin["tests_head"])) if ref != original}
    for anchor in anchors or ("HEAD",):
        if (anchor == pin["candidate"] or not ancestor(pin["candidate"], anchor)
                or (anchor != "HEAD" and not ancestor(anchor, "HEAD"))):
            return problem
    if not exact_file(path, pin, anchors=anchors):
        return problem
    return ""


def retained_contract(o):
    """Carry a validated retirement omitted by an older tests handoff into the normal build save."""
    _, names = pinning(o)
    if MANIFEST not in names and retirement(o):
        return {"contract": [*names, MANIFEST]}
    return {}


def _norm_path(p: str) -> str:
    return str(p or "").replace("\\", "/").lstrip("./")


def _case_matches_file(case_file: str, contract_path: str, runner_root: str) -> bool:
    cf = _norm_path(case_file)
    cp = _norm_path(contract_path)
    if not cf or not cp:
        return False
    if cf == cp:
        return True
    root = _norm_path(runner_root).rstrip("/")
    if root and f"{root}/{cf}" == cp:
        return True
    return cp.endswith("/" + cf)


def review_cited_unit_tests(o: dict, *, active_only: bool = False) -> set[str]:
    """Non-planned unit tests in `contract` explicitly cited by blocking independent review findings.

    When `active_only` is True, inspects only the currently active review-fix findings (for build prompts).
    Otherwise scans all blocking refusals in this slice's `reviews` so a review-approved update stays valid
    across preliminary approval -> `verify_head` full-gate verification and subsequent repair rounds.
    Never unlocks `runner_config`, files owning planned `cases`, or contracts belonging to merged slices.
    """
    reviews = o.get("reviews") or []
    findings: list[dict] = []
    if active_only:
        if o.get("fix") != "review":
            return set()
        if (pending := o.get("pending_review_findings") or {}) and pending.get("head") and pending.get("indices"):
            ref = next((r for r in reversed(reviews) if r.get("verdict") == "refuse" and r.get("head") == pending["head"]), None)
            if ref:
                raw = ref.get("findings") or []
                findings = [raw[i] for i in pending["indices"] if 0 <= i < len(raw)]
        else:
            target = o.get("review_head") or o.get("built_head")
            ref = next((r for r in reversed(reviews) if r.get("verdict") == "refuse" and r.get("head") == target), None)
            if ref:
                findings = [f for f in (ref.get("findings") or []) if f.get("severity") in ("P0", "P1")]
    else:
        for ref in reviews:
            if ref.get("verdict") != "refuse":
                continue
            findings.extend(f for f in (ref.get("findings") or []) if f.get("severity") in ("P0", "P1"))
    if not findings:
        return set()
    _, names = pinning(o)
    if not names:
        return set()
    s = oneshot_slice.current({"oneshot": o}) or o
    config = {_norm_path(p) for p in (s.get("runner_config") or o.get("runner_config") or [])}
    cases = s.get("cases") or o.get("cases") or []
    root = str(s.get("runner_root") or o.get("runner_root") or "")
    merged_contracts = {
        _norm_path(p)
        for row in (o.get("slices") or [])
        if row.get("stage") == "merged" or (row.get("merge") or {}).get("commit")
        for p in (row.get("contract") or [])
    }
    text = "\n".join(
        str(f.get(k) or "")
        for f in findings
        for k in ("location", "reason", "evidence", "repro")
    )
    if not text.strip():
        return set()
    base_counts: dict[str, int] = {}
    for p in names:
        b = Path(_norm_path(p)).name
        base_counts[b] = base_counts.get(b, 0) + 1
    unlocked: set[str] = set()
    for p in names:
        norm = _norm_path(p)
        if norm in config or norm in merged_contracts:
            continue
        if any(_case_matches_file(str(c[2]), norm, root) for c in cases if len(c) > 2 and c[2]):
            continue
        base = Path(norm).name
        if norm in text or (base_counts.get(base) == 1 and re.search(rf"(?<![\w/\\.-]){re.escape(base)}(?![\w.-])", text)):
            unlocked.add(p)
    return unlocked


def pinning(o: dict) -> tuple[str, list[str]]:
    """`(tests_head, contract)` the pins compare: the active slice's own, never the run's whole list. The run's
    own for an unsliced run."""

    s = oneshot_slice.current({"oneshot": o})
    if s:
        return str(s.get("tests_head") or ""), [str(n) for n in s.get("contract") or []]
    return str(o.get("tests_head") or ""), [str(n) for n in o.get("contract") or []]


def regression(spec: dict) -> list[list[str]]:
    """The pinned cases of every slice already merged to `main`, as `[classname, name, file]`: the ordinary
    regression checks a later slice's run reports and passes, never pins it may not touch."""

    pins = oneshot_slice._union_cases(oneshot_slice.merged_parts(spec))
    current = oneshot_slice.current(spec)
    if revision := current.get("revision"):
        # Only an explicitly replaced test name with the same ID gets a new identity. Check all others verbatim.
        names = {test["id"]: test["test_name"] for test in spec["oneshot"]["design"]["tests"]}
        changed = [name for tid, name in revision["tests"].items() if tid in names and names[tid] != name]
        return [pin for pin in pins if not any(oneshot_slice.named(name, pin[1]) for name in changed)]
    return pins


def _ancestry_error(base: str, path: Path, cmd: list[str], done: subprocess.CompletedProcess) -> str:
    stderr = (done.stderr or "").strip()
    stdout = (done.stdout or "").strip()
    out = f"stderr={stderr}" if stderr else (f"stdout={stdout}" if stdout else "stderr=(empty)")
    return (f"HEAD 가 계약 테스트 커밋 {base[:12]} 위에 있지 않다 — "
            f"{' '.join(cmd)} (cwd={path}, exit={done.returncode}) — {out}")


def differences(path: Path, o: dict):
    base, names = pinning(o)
    if not base:
        yield "", "", "", "계약 테스트 커밋이 아직 없다 — 계약 테스트를 먼저 고정한다"
        return
    cmd = ["git", "merge-base", "--is-ancestor", base, "HEAD"]
    done = specs.sh(cmd, path)
    if done.returncode:
        yield "", "", "", _ancestry_error(base, path, cmd, done)
        return
    if pin := retirement(o):
        if why := retirement_problem(path, o, pin):
            yield MANIFEST, pin["after"], "", why
            return
        if MANIFEST in names:
            names.remove(MANIFEST)
    # Compare in one batch on the usual clean turn; use individual reads for errors and long Windows commands.
    before_ids, after_ids = [], []
    if names and sum(len(base) + len(n) + 5 for n in names) < 12000:
        old = specs.sh(["git", "rev-parse", *(f"{base}:{n}" for n in names)], path)
        now = specs.sh(["git", "hash-object", "--", *names], path)
        if not old.returncode and not now.returncode:
            before_ids, after_ids = old.stdout.splitlines(), now.stdout.splitlines()
    batch = len(before_ids) == len(after_ids) == len(names)
    unlocked = review_cited_unit_tests(o)
    for i, name in enumerate(names):
        if batch and before_ids[i] == after_ids[i]:
            continue
        try:
            new = (path / name).read_bytes()
        except OSError:
            yield name, "", "", f"계약 테스트 `{name}` 가 없다 — 새 테스트는 새 파일에 쓴다"
            continue
        if name in unlocked:
            continue
        if batch:
            before, after = before_ids[i], after_ids[i]
        else:
            old = specs.sh(["git", "rev-parse", "--verify", f"{base}:{name}"], path)
            now = specs.sh(["git", "hash-object", "--", name], path)
            if old.returncode or now.returncode:
                yield name, "", "", f"계약 테스트 `{name}` 의 고정 내용을 확인할 수 없다"
                continue
            before, after = old.stdout.strip(), now.stdout.strip()
            if before == after:
                continue
        blob = subprocess.run(["git", "cat-file", "blob", before], cwd=path, capture_output=True)
        if blob.returncode:
            yield name, "", "", f"계약 테스트 `{name}` 의 고정 내용을 읽을 수 없다"
        elif not refactor_run.equivalent(name, blob.stdout, new):
            yield name, before, after, f"계약 테스트 `{name}` 가 바뀌었다 — 계약 테스트와 그 설정은 고치지 않는다. 새 테스트는 새 파일에 쓴다"


def pinned(path: Path, o: dict) -> str:
    return next((why for _, _, _, why in differences(path, o)), "")


def screen_differences(path: Path, spec: dict):
    """Check the worktree against synced main if it includes the pinned squash commit, otherwise the pin."""

    scr = (spec.get("oneshot") or {}).get("screen") or {}
    synced = str(scr.get("synced") or scr.get("base") or "")

    @cache
    def synced_after(commit: str) -> bool:
        if not synced or synced == commit:
            return False
        return specs.sh(["git", "merge-base", "--is-ancestor", commit, synced], path).returncode == 0

    for pin in scr.get("pins") or []:
        commit = str(pin.get("commit") or "")
        for name in pin.get("contract") or []:
            if not commit:
                yield name, "", "", f"머지된 조각 {pin.get('slice')} 의 머지 커밋이 없어 `{name}` 을 비교할 수 없다"
                continue
            old = specs.sh(["git", "rev-parse", "--verify", f"{commit}:{name}"], path)
            if old.returncode:
                yield name, "", "", f"머지된 조각 {pin.get('slice')} 의 계약 파일 `{name}` 이 `main` 의 그 커밋에 없다"
                continue
            try:
                new = (path / name).read_bytes()
            except OSError:
                yield name, "", "", f"계약 테스트 `{name}` 가 없다 — 새 테스트는 새 파일에 쓴다"
                continue
            now = specs.sh(["git", "hash-object", "--", name], path)
            if now.returncode:
                yield name, "", "", f"계약 테스트 `{name}` 의 내용을 확인할 수 없다"
                continue
            # Choose the baseline before comparing so reverting a newer contract to the old pin is caught too.
            if synced_after(commit):
                current = specs.sh(["git", "rev-parse", "--verify", f"{synced}:{name}"], path)
                if not current.returncode:
                    old = current
            if old.stdout.strip() == now.stdout.strip():
                continue
            blob = subprocess.run(["git", "cat-file", "blob", old.stdout.strip()], cwd=path, capture_output=True)
            if blob.returncode:
                yield name, "", "", f"계약 테스트 `{name}` 의 고정 내용을 읽을 수 없다"
            elif not refactor_run.equivalent(name, blob.stdout, new):
                yield name, "", "", (f"계약 테스트 `{name}` 가 머지된 조각의 것과 바뀌었다 — 계약 테스트와 그 설정은 "
                                      "고치지 않는다. 새 테스트는 새 파일에 쓴다")


def screen_pinned(path: Path, spec: dict) -> str:
    return next((why for _, _, _, why in screen_differences(path, spec)), "")


def hold(path: Path, run, spec: dict) -> bool:
    """Route verified content differences independently of the builder's reply or escalation history."""

    from . import handoff

    o = spec["oneshot"]
    base, names = pinning(o)
    if turn_stage(o) not in ("build", "build-front") or not base or not names:
        return False
    past = spec.get("escalations") or []
    try:
        changed = list(differences(path, o))
    except (OSError, subprocess.SubprocessError) as exc:
        # Routing is optional; the build's mandatory pin check still owns acceptance.
        errorlog.record("oneshot-pin-routing", type(exc).__name__)
        return False
    if not changed or any(not after for _, _, after, _ in changed):
        return False
    reason = (f"고정 기준 {base}에서 변경된 파일을 계약 테스트 단계에서 검토합니다. "
              "각 차이를 승인된 설계와 대조해 필요한 테스트 데이터 수정만 남기고, 그 밖의 차이는 복원하세요. "
              "기존 검증 조건과 실측 요구를 유지하고 계약 테스트를 다시 검증하세요.")
    changes = [{"id": name, "before": before, "after": after} for name, before, after, _ in changed]
    entry = {"ts": time.time(), "rev": spec["rev"], "source": "pin-check", "turn": run.turn,
             "escalation": {"condition": "구현 단계에서 고정된 계약 파일의 내용이 변경됐습니다"},
             "answer": {"kind": "person", "proposed": "spec-update",
                        "value": {"scope": "fixtures", "reason": reason, "changes": changes}}}
    handoff.person(spec, run, [*past, entry], "고정된 계약 파일이 변경됐습니다. 계약 테스트 단계에서 검토할지 결정하세요.")
    return True
