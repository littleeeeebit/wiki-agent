"""Pure classification, prompt formatting, and view helpers for pinned contract test `fake` findings.

Leaf module: imports only stdlib and pure oneshot helpers (`oneshot_contract`, `oneshot_fix`,
`oneshot_names`, `oneshot_slice`) so `oneshot_review`, `oneshot_build`, and `oneshot_fake_api` can
share one source of truth with zero circular or lazy imports.
"""

from __future__ import annotations

import json
import os
import posixpath
from pathlib import Path

from . import oneshot_fix, oneshot_names, oneshot_slice
from .oneshot_refusal import area_of, ruled_out, waits

MAX_AUTO_FAKE_FIX = 1
MAX_NOTE = 2_000


def canon(path: str) -> str:
    return posixpath.normpath(str(path or "").strip().replace("\\", "/"))


def faked_file(root: Path, file: str) -> Path | None:
    """Only a regular checkout file. A line/stream suffix can pass is_file on Windows."""
    if not (isinstance(file, str) and file) or ":" in os.path.splitdrive(file)[1]:
        return None
    if not Path(os.path.normpath(root / file)).is_relative_to(os.path.normpath(root)):
        return None
    try:
        path = Path(os.path.realpath(root / file))
        return path if path.is_relative_to(os.path.realpath(root)) and path.is_file() else None
    except (OSError, ValueError):
        return None


def _same_in_checkout(root: Path, target: Path, candidates: list[str]) -> bool:
    for cand in candidates:
        try:
            resolved = faked_file(root, cand)
            if resolved is not None and os.path.samefile(target, resolved):
                return True
        except OSError:
            continue
    return False


def annotate_fakes(spec: dict, seen: Path, findings: list[dict], cases=None) -> None:
    """Tag unpinned `fake` findings owned by already-merged slices while `seen` is still mounted."""

    merged = oneshot_slice.merged(spec)
    if not merged:
        return
    for f in findings:
        if not f.get("fake") or f.get("pinned") or not f.get("file"):
            continue
        target = faked_file(seen, f["file"])
        if target is None:
            continue
        if match := _case_at(cases or {}, seen, f["file"]):
            path, case = match
            if case["owner"]:
                f.update(file=path, owner_slice=case["owner"], owner_is_case_file=True)
            continue
        for m in merged:
            shared = oneshot_fix._shared_runner_files(m)
            owned_files = [str(p) for p in m.get("contract") or [] if p and str(p) not in shared]
            if not _same_in_checkout(seen, target, owned_files):
                continue
            case_files = [str(p) for p in oneshot_fix._case_files(m)]
            f["owner_slice"] = str(m["id"])
            f["owner_is_case_file"] = _same_in_checkout(seen, target, case_files)
            break


def _case_rel_path(tree: Path, file_path: str, runner_root: str) -> str:
    p = Path(file_path.replace("\\", "/"))
    if not p.is_absolute():
        return canon(posixpath.join(runner_root, p.as_posix()))
    try:
        return canon(p.resolve().relative_to(tree.resolve()).as_posix())
    except ValueError:
        return canon(p.as_posix())


def _case_tests(row, tests, tree):
    contracts = {canon(p): p for p in row.get("contract") or []}
    files = {}
    for case in row.get("cases") or []:
        if not (isinstance(case, (list, tuple)) and len(case) >= 3 and case[2]):
            continue
        path = _case_rel_path(tree, str(case[2]), row.get("runner_root") or "")
        if path in contracts:
            files.setdefault(contracts[path], {}).update(
                (t["id"], t) for t in tests if t.get("test_name") and oneshot_names.named(t["test_name"], str(case[1])))
    return files


def _related_tests(design, current, ctx):
    modules = set(current.get("modules") or []) | set(ctx.get("modules") or [])
    requirements = set(current.get("requirements") or []) | set(ctx.get("requirements") or [])
    all_modules = {m["id"] for m in design.get("modules") or design.get("api") or []}
    related = []
    for test in design.get("tests") or []:
        deps = set(test.get("depends_on") or [])
        if deps & modules or (not deps & all_modules and deps & requirements):
            related.append(test)
    return related


def review_cases(spec: dict, active: list[dict], ctx: dict) -> dict:
    """Only a pinned case directly testing this slice can extend a fake's references."""
    o = spec["oneshot"]
    current = oneshot_slice.current(spec)
    related = _related_tests(o.get("design") or {}, current, ctx)
    index = {}
    # A merged repair supersedes the original file's cases, without acquiring its slice.
    for row in oneshot_slice.merged_parts(spec) if current else ():
        owner = row.get("slice") or row["id"]
        if owner == current.get("slice"):
            continue
        tests = [t for t in related if "tests" not in row or t["id"] in row["tests"]]
        files = _case_tests(row, tests, Path(row.get("worktree") or "."))
        for path in row.get("contract") or []:
            if path in files or path in index:
                index[path] = {"owner": owner, "tests": files.get(path, {})}
    row = current or o
    for path in row.get("contract") or []:
        index.pop(path, None)
    tree = Path(row.get("worktree") or spec.get("worktree") or ".")
    for path, hits in _case_tests(row, active, tree).items():
        index[path] = {"owner": "", "tests": hits}
    return index


def _case_at(cases, seen, file):
    if seen is None or not (target := faked_file(seen, file)):
        return None
    for path, case in cases.items():
        if _same_in_checkout(seen, target, [path]):
            return path, case
    return None


def case_rules_text(rules: dict) -> str:
    if "fake_cases" not in rules:
        return ""
    rows = [{"file": path, "owner": case["owner"] or "active",
             "tests": list(case["tests"].values()) if case["owner"] else list(case["tests"])}
            for path, case in rules["fake_cases"].items() if case["tests"]]
    text = ("\nFor a `fake` finding on a listed case use only the design test IDs bound to its file below. "
            "Earlier slices' IDs are additional permissions only for that file's `fake` finding. "
            "Their files remain locked. Report conflicts with approved test scenarios for owner decision.\n"
            + json.dumps(rows, ensure_ascii=False) + "\n") if rows else ""
    if not rules["tests"]:
        text += ("No active design tests. Only the earlier cases listed here can be tagged `fake`. "
                 "For other files report concrete behavior or coverage gaps against an allowed module or "
                 "requirement as ordinary findings, without `fake`. Never invent a test ID.\n")
    return text


def check_breaks(f: dict, rules: dict) -> None:
    if "design_conflict" in f and not (f.get("fake") and isinstance(f["design_conflict"], bool)):
        raise ValueError("`design_conflict` 는 `fake` 발견이 승인 설계와 충돌하는지 나타내는 참·거짓 값이다")
    allowed, breaks = rules.get("anchors") or set(), f.get("breaks")
    tests = rules.get("tests", set())
    if f.get("fake") and (match := _case_at(rules.get("fake_cases", {}), rules.get("seen"), f.get("file"))):
        tests = set(match[1]["tests"])
        allowed = (allowed - rules["tests"]) | tests
        if not tests:
            raise ValueError("이 파일에 연결된 검토 대상 테스트가 없다. 확인한 동작 결함은 허용된 항목으로 일반 지적한다")
    if breaks is not None and not (isinstance(breaks, list) and all(isinstance(b, str) and b in allowed for b in breaks)):
        raise ValueError(f"`breaks` 는 입력에 적힌 설계 항목·요구 번호의 목록이다 — 받은 값 {breaks}")
    if f.get("fake") and not set(breaks or ()) & tests:
        raise ValueError("`fake` 발견의 `breaks` 에는 그 가짜가 대신 서는 설계 테스트 번호(T…)를 적는다 — "
                         + (", ".join(sorted(tests)) or "연결된 테스트가 없으면 동작 결함을 일반 지적으로 보고한다"))


def _active_case_files_for_breaks(spec: dict, breaks: list[str]) -> list[str]:
    wanted = {str(b) for b in breaks if b}
    if not wanted:
        return []
    row = oneshot_slice.current(spec) or spec["oneshot"]
    tree = Path(row.get("worktree") or spec.get("worktree") or ".")
    tests = oneshot_slice.part(spec)[0].get("tests") or []
    return sorted(path for path, hits in _case_tests(row, tests, tree).items() if wanted.intersection(hits))


def _normalize_item(f: dict, target_files: list[str], *, helper_file: str = "", owner_slice: str = "") -> dict:
    return {
        "file": str(f.get("file") or ""),
        "location": str(f.get("location") or ""),
        "fake": str(f.get("fake") or ""),
        "reason": str(f.get("reason") or ""),
        "evidence": str(f.get("evidence") or ""),
        "area": str(f.get("area") or ""),
        "breaks": [str(b) for b in f.get("breaks") or [] if b],
        "target_files": sorted(set(target_files)),
        "helper_file": helper_file,
        "owner_slice": owner_slice,
        "design_conflict": f.get("design_conflict") is True,
    }


def _blocking(found: dict) -> list[dict]:
    return [f for f in found.get("findings") or [] if f.get("severity") != "P2" and not waits(f)]


def classify_fakes(spec: dict, found: dict) -> tuple[list[dict], list[dict]]:
    """Split blocking non-ruled-out `fake` findings into `(active_items, upstream_items)`."""

    o = spec["oneshot"]
    active: list[dict] = []
    upstream: list[dict] = []
    for f in _blocking(found):
        if not f.get("fake") or ruled_out(o, f):
            continue
        file_path = canon(str(f.get("file") or ""))
        if f.get("pinned"):
            active.append(_normalize_item(f, [file_path]))
        elif owner := str(f.get("owner_slice") or ""):
            resolved = [] if f.get("owner_is_case_file") else _active_case_files_for_breaks(spec, f.get("breaks") or [])
            if resolved:
                active.append(_normalize_item(f, resolved, helper_file=file_path, owner_slice=owner))
            else:
                upstream.append(_normalize_item(f, [file_path], owner_slice=owner))
    return active, upstream


def attempt_key(item: dict) -> str:
    targets = ",".join(sorted(item.get("target_files") or [item.get("file") or ""]))
    breaks = ",".join(sorted(str(b) for b in item.get("breaks") or []))
    return f"{targets}|{breaks}"


def other_blocking_indices(o: dict, found: dict) -> list[int]:
    blocking_ids = {id(f) for f in _blocking(found)}
    return [
        idx for idx, f in enumerate(found.get("findings") or [])
        if id(f) in blocking_ids and not ruled_out(o, f)
        and not (f.get("fake") and (f.get("pinned") or f.get("owner_slice")))
    ]


def detail_text(items: list[dict]) -> str:
    parts = [f"{it['file']} ({it['location']}) {it['fake']}: {it['reason']}" for it in items]
    return "고정한 계약 테스트에 가짜가 있어 빌드가 고칠 수 없다 — " + " / ".join(parts)


def build_fake_fix(head: str, round_no: int, items: list[dict], other_indices: list[int], note: str = "") -> dict:
    return {
        "head": head,
        "round": round_no,
        "items": items,
        "target_files": sorted({p for it in items for p in it["target_files"]}),
        "helper_files": sorted({it["helper_file"] for it in items if it.get("helper_file")}),
        "note": note,
        "other_indices": list(other_indices),
    }


def bump_attempts(current: dict | None, items: list[dict], *, minimum: int = 0) -> dict:
    attempts = dict(current or {})
    for it in items:
        key = attempt_key(it)
        attempts[key] = max(int(attempts.get(key, 0)) + 1, minimum)
    return attempts


def _groups(upstream, active):
    by_owner = {}
    for item in upstream:
        by_owner.setdefault(item["owner_slice"], []).append(item)
    if active:
        by_owner[None] = active
    return [{"kind": "upstream" if owner else "repeat", "owner_slice": owner, "items": items}
            for owner, items in by_owner.items()]


def next_stop(shown: dict, stage: str) -> dict | None:
    if not shown.get("remaining"):
        return None
    group, *rest = shown["remaining"]
    card = {**group, "remaining": rest, "auto_attempted": False,
            "head": shown["head"], "round": shown["round"], "other_indices": shown["other_indices"]}
    return {"reason": "fake", "state": stage, "detail": detail_text(group["items"]), "fake_review": card}


def plan_review_action(spec: dict, reviews: list[dict], found: dict) -> dict | None:
    """Decide whether blocking `fake` findings auto-return to `tests` or stop with a decision card."""

    active_items, upstream_items = classify_fakes(spec, found)
    if not active_items and not upstream_items:
        return None
    o = spec["oneshot"]
    others = other_blocking_indices(o, found)
    attempts = dict(o.get("fake_attempts") or {})
    attempted = any(int(attempts.get(attempt_key(it), 0)) >= MAX_AUTO_FAKE_FIX for it in active_items)
    if not upstream_items and not attempted and not any(it["design_conflict"] for it in active_items):
        return {
            "mode": "auto_rewrite",
            "fake_fix": build_fake_fix(found["head"], len(reviews), active_items, others),
            "fake_attempts": bump_attempts(attempts, active_items),
        }
    first, *remaining = _groups(upstream_items, active_items)
    return {
        "mode": "stop",
        "detail": detail_text(first["items"]),
        "fake_review": {
            **first,
            "remaining": remaining,
            "head": found["head"],
            "round": len(reviews),
            "auto_attempted": attempted and not upstream_items,
            "other_indices": others,
        },
    }


def trapped_review_defects(o: dict, review_round: int | None) -> list[dict]:
    reviews = o.get("reviews") or []
    last_ts = 0.0
    if review_round and 1 <= review_round <= len(reviews):
        last_ts = float(reviews[review_round - 1].get("ts") or 0.0)
    return [
        w for w in o.get("defects_pending") or []
        if isinstance(w, dict) and w.get("stage") == "review"
        and (not last_ts or float(w.get("ts") or 0.0) >= last_ts)
    ]


def reconstruct_legacy(o: dict) -> dict | None:
    reviews = o.get("reviews") or []
    last = reviews[-1] if reviews else None
    if not last or last.get("verdict") != "refuse":
        return None
    items = [
        _normalize_item(f, [canon(str(f.get("file") or ""))])
        for f in _blocking(last)
        if f.get("fake") and f.get("pinned")
    ]
    if not items:
        return None
    return {
        "head": str(last.get("head") or ""),
        "round": len(reviews),
        "kind": "repeat",
        "auto_attempted": bool(o.get("fake_attempts")),
        "owner_slice": None,
        "items": items,
        "other_indices": other_blocking_indices(o, last),
    }


def view_of(spec: dict) -> dict | None:
    o = spec.get("oneshot") or {}
    stopped = o.get("stopped") or {}
    if stopped.get("reason") != "fake" or o.get("working"):
        return None
    raw = stopped.get("fake_review")
    data = dict(raw) if isinstance(raw, dict) else reconstruct_legacy(o)
    if not data:
        return None
    if data["kind"] == "upstream" and not data.get("owner_slice") and data.get("items"):
        first, *remaining = _groups(data["items"], [])
        data.update(first, remaining=remaining)
    other = list(data.get("other_indices") or [])
    return {
        **data,
        "remaining_count": len(data.get("remaining") or []),
        "other_indices": other,
        "has_other_findings": bool(other),
        "other_count": len(other),
        "trapped_defects_count": len(trapped_review_defects(o, data.get("round"))),
    }


def ruling_key(item: dict) -> tuple[str, str]:
    area = area_of(item)
    if area:
        return area, str(item.get("area") or area)
    fallback = f"{canon(str(item.get('file') or ''))} {' '.join(sorted(item.get('breaks') or []))}".strip().casefold()
    return fallback, fallback


def tests_prompt(fake_fix: dict) -> str:
    """Crisp instruction block prepended to `tests_text` during a contract-fake rewrite turn."""

    targets = ", ".join(f"`{p}`" for p in fake_fix.get("target_files") or [])
    helpers = [str(p) for p in fake_fix.get("helper_files") or [] if p]
    lines = [
        "## Review finding: remove prohibited fake from pinned contract test(s)\n",
        f"Edit these contract test file(s) so normal happy-path flows use real service evidence: {targets or '(see items below)'}.",
        "Never initiate a real transaction merely to satisfy a test. If approved evidence or authorization is "
        "missing, report the contract conflict and ask the owner before proceeding.",
        "Keep a local fault-injection HTTP server only when testing an explicit error or edge response "
        "(such as HTTP 429, empty HTTP 200, CAPTCHA, malformed payload, or timeout) that cannot be forced on a live server.",
    ]
    if helpers:
        lines.append(
            "Do NOT modify earlier merged slices' helper file(s) ("
            + ", ".join(f"`{p}`" for p in helpers)
            + "). Rewrite only the active slice's listed target test file(s) to call real services."
        )
    lines.append(
        "Leave application production code and all other pinned contract files unchanged. "
        "Keep every planned `test_name` exact and end with the `oneshot-runner` block. "
        "Never weaken contract assertions, delete existing checks, or accept UNKNOWN/error fallbacks "
        "as happy-path passes; if live production fails the contract, keep the assertion strict or report the defect."
    )
    if note := str(fake_fix.get("note") or "").strip():
        lines.append(f"\nOwner guidance:\n{note}")
    lines.append("\nFlagged finding(s):\n")
    for it in fake_fix.get("items") or []:
        breaks = ", ".join(it.get("breaks") or [])
        lines.append(
            f"- `{it.get('file')}` (`{it.get('location')}`, breaks: {breaks}) — fake: {it.get('fake')}\n"
            f"  reason: {it.get('reason')}\n  evidence: {it.get('evidence')}"
        )
    return "\n".join(lines) + "\n\n"
