"""Pure classification, prompt formatting, and view helpers for pinned contract test `fake` findings.

Leaf module: imports only stdlib and pure oneshot helpers (`oneshot_contract`, `oneshot_fix`,
`oneshot_names`, `oneshot_slice`) so `oneshot_review`, `oneshot_build`, and `oneshot_fake_api` can
share one source of truth with zero circular or lazy imports.
"""

from __future__ import annotations

import os
import posixpath
from pathlib import Path

from . import oneshot_fix, oneshot_names, oneshot_slice

MAX_AUTO_FAKE_FIX = 1
MAX_NOTE = 2_000


def canon(path: str) -> str:
    return posixpath.normpath(str(path or "").strip().replace("\\", "/"))


def _resolve_in_root(root: Path, file: str) -> Path | None:
    if not (isinstance(file, str) and file):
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
            resolved = _resolve_in_root(root, cand)
            if resolved is not None and os.path.samefile(target, resolved):
                return True
        except OSError:
            continue
    return False


def annotate_fakes(spec: dict, seen: Path, findings: list[dict]) -> None:
    """Tag unpinned `fake` findings owned by already-merged slices while `seen` is still mounted."""

    merged = oneshot_slice.merged(spec)
    if not merged:
        return
    for f in findings:
        if not f.get("fake") or f.get("pinned") or not f.get("file"):
            continue
        target = _resolve_in_root(seen, f["file"])
        if target is None:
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


def _planned_test_names(spec: dict, wanted: set[str]) -> list[str]:
    design = oneshot_slice.part(spec)[0] if oneshot_slice.current(spec) else (spec.get("oneshot") or {}).get("design") or {}
    return [str(t["test_name"]) for t in design.get("tests") or []
            if isinstance(t, dict) and str(t.get("id")) in wanted and t.get("test_name")]


def _case_matches(case, names: list[str], tree: Path, root: str, contracts: dict[str, str]) -> str:
    if not (isinstance(case, list) and len(case) >= 3 and case[2]):
        return ""
    if not any(oneshot_names.named(name, str(case[1])) for name in names):
        return ""
    rel = _case_rel_path(tree, str(case[2]), root)
    return contracts.get(rel, "")


def _active_case_files_for_breaks(spec: dict, breaks: list[str]) -> list[str]:
    wanted = {str(b) for b in breaks if b}
    if not wanted:
        return []
    names = _planned_test_names(spec, wanted)
    if not names:
        return []
    o = spec["oneshot"]
    contracts = {canon(p): str(p) for p in o.get("contract") or [] if p}
    root = str(o.get("runner_root") or "")
    tree = Path(spec["worktree"]) if spec.get("worktree") else Path.cwd()
    return sorted({
        hit for case in o.get("cases") or []
        if (hit := _case_matches(case, names, tree, root, contracts))
    })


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
    }


def _area_of(f: dict) -> str:
    return " ".join(str(f.get("area") or "").split()).casefold()


def _waits(f: dict) -> bool:
    return "device" in f or "later" in f


def _blocking(found: dict) -> list[dict]:
    return [f for f in found.get("findings") or [] if f.get("severity") != "P2" and not _waits(f)]


def _ruled_out(o: dict, f: dict) -> bool:
    return f.get("severity") == "P1" and (o.get("rulings") or {}).get(_area_of(f), {}).get("keep") == "build"


def classify_fakes(spec: dict, found: dict) -> tuple[list[dict], list[dict]]:
    """Split blocking non-ruled-out `fake` findings into `(active_items, upstream_items)`."""

    o = spec["oneshot"]
    active: list[dict] = []
    upstream: list[dict] = []
    for f in _blocking(found):
        if not f.get("fake") or _ruled_out(o, f):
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
        if id(f) in blocking_ids and not f.get("fake") and not _ruled_out(o, f)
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


def plan_review_action(spec: dict, reviews: list[dict], found: dict) -> dict | None:
    """Decide whether blocking `fake` findings auto-return to `tests` or stop with a decision card."""

    active_items, upstream_items = classify_fakes(spec, found)
    if not active_items and not upstream_items:
        return None
    o = spec["oneshot"]
    others = other_blocking_indices(o, found)
    attempts = dict(o.get("fake_attempts") or {})
    if not upstream_items and all(int(attempts.get(attempt_key(it), 0)) < MAX_AUTO_FAKE_FIX for it in active_items):
        return {
            "mode": "auto_rewrite",
            "fake_fix": build_fake_fix(found["head"], len(reviews), active_items, others),
            "fake_attempts": bump_attempts(attempts, active_items),
        }
    items = upstream_items or active_items
    slices = sorted({it["owner_slice"] for it in upstream_items if it.get("owner_slice")})
    return {
        "mode": "stop",
        "detail": detail_text(items),
        "fake_review": {
            "head": found["head"],
            "round": len(reviews),
            "kind": "upstream" if upstream_items else "repeat",
            "auto_attempted": bool(not upstream_items),
            "owner_slice": slices[0] if len(slices) == 1 else None,
            "items": items,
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
    other = list(data.get("other_indices") or [])
    return {
        **data,
        "other_indices": other,
        "has_other_findings": bool(other),
        "other_count": len(other),
        "trapped_defects_count": len(trapped_review_defects(o, data.get("round"))),
    }


def ruling_key(item: dict) -> tuple[str, str]:
    area = _area_of(item)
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
        f"Edit these contract test file(s) so normal happy-path flows call the real external services: {targets or '(see items below)'}.",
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
        "Keep every planned `test_name` exact and end with the `oneshot-runner` block."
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
