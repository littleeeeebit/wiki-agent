"""Owner approval and the current build's required measurement evidence."""

import hashlib
import stat
from pathlib import Path

from .oneshot_evidence_files import committed, plain, strict
from . import oneshot_slice   # pure: the slice view of the design, no records


def owned_tests(o: dict, tests: list[dict]) -> list[dict]:
    """`tests` of the active slice (its own part of the design), or every test of an unsliced run."""

    own = oneshot_slice.owns(o)
    return tests if own is None else [t for t in tests if t.get("id") in own]


def deferred(o: dict) -> dict[tuple[str, str, str], str]:
    """The deferred contract checks of the active slice's planned tests, or the run's own for an unsliced one."""

    return {(b["classname"], t["test_name"], b["file"]): b["episode"]
            for t in owned_tests(o, (o.get("design") or {}).get("tests", [])) if (b := t.get("after_measure"))}


def deferred_of(o: dict) -> dict[tuple[str, str, str], str]:
    """The slice-scoped deferred checks (`deferred` already reads the active slice's part)."""

    return deferred(o)


def missing_evidence(o: dict, record: dict) -> str:
    due = deferred(o)
    if not due:
        return ""
    proven = {(tuple(pin), episode["id"]) for episode in record.get("episodes") or []
              if episode.get("ok") and episode.get("contracts_passed") for pin in episode.get("contracts") or []}
    if record.get("head") != o.get("built_head") or record.get("tests_head") != o.get("tests_head") or due.items() - proven:
        return "이 빌드의 실측 후 계약 검사 통과 기록이 필요하다"
    return ""


def owner_approval(o: dict) -> dict | None:
    """The latest owner decision applies across rebuilds of this run."""
    last = next((m for m in reversed(o.get("measures") or []) if m.get("owner")), None)
    return last if last and last["owner"].get("approve") is True else None


def measured(o: dict, head: str) -> dict | None:
    """Keep the owner's decision separate from the latest build's required evidence."""
    last = (o.get("measures") or [None])[-1]
    if not head or not last or last.get("head") != head or missing_evidence(o, last):
        return None
    if last.get("n") is not None and last["n"] == o.get("measure_restart_after"):
        return None
    approval = owner_approval(o)
    if approval and (last is approval or last.get("mode") == "auto" and last.get("status") == "passed"):
        return last
    return None


def ready_for_review(o: dict) -> bool:
    last = (o.get("measures") or [{}])[-1]
    return last.get("status") == "passed" and bool(measured(o, o.get("built_head")))


def next_mode(o: dict) -> str:
    """`owner` once the server's own measurement of the built HEAD passed every metric that needs no person, and
    nothing since; else `auto`: the owner is called only when a machine has nothing left to find."""

    last = (o.get("measures") or [None])[-1]
    if owner_approval(o):
        return "auto"
    return "owner" if last and last.get("mode") == "auto" and last["status"] == "passed" \
        and last["head"] == o.get("built_head") and not missing_evidence(o, last) else "auto"


def plan_revision(spec, head):
    active = oneshot_slice.current(spec)
    if active.get("resume_slice"):
        return oneshot_slice.find(spec, active["slice"])["merge"]["commit"]
    return head


def pre_latest(o, head):
    return {r["id"]: r for r in o.get("pre_measures") or [] if r["head"] == head}


def pre_passes(o, head):
    return [r for r in pre_latest(o, head).values() if r["status"] == "passed"]


def preserved_file(root, n, item):
    base = root / str(n) / "files"
    file = base / item["path"]
    try:
        if not file.is_relative_to(base) or ".." in file.parts or not plain(file):
            return None
        for parent in file.parents:
            if not plain(parent, stat.S_IFDIR):
                return None
            if parent == root:
                break
        with file.open("rb") as stream:
            if file.stat().st_size == item["bytes"] and hashlib.file_digest(stream, "sha256").hexdigest() == item["sha256"]:
                return file
    except OSError:
        return None


def preserved(root, entry, run):
    if not run or run["status"] != "passed":
        return False
    folder = root / str(run["n"])
    if not plain(root, stat.S_IFDIR) or not plain(folder, stat.S_IFDIR):
        return False
    if not all(plain(folder / name) for name in ("report.json", "pre-measure.log", "pre-measure.log.times", "manifest.json")):
        return False
    if strict((folder / "manifest.json").read_text(encoding="utf-8")) != run:
        return False
    if hashlib.sha256((folder / "report.json").read_bytes()).hexdigest() != run["report_sha256"]:
        return False
    files = {item["id"]: item for item in run["artifacts"]}
    for item in entry["artifacts"]:
        if item.get("required", True):
            kept = files.get(item["id"])
            if not kept or kept["path"] != item["path"] or not preserved_file(root, run["n"], kept):
                return False
    return True


def pre_problem(spec, folder, plan=None):
    """Recheck on review entry too, including after a repair or a server restart."""
    o = oneshot_slice.reading(spec)
    head = o.get("built_head")
    try:
        if plan is None:
            tree = Path(oneshot_slice.current(spec).get("worktree") or spec["worktree"])
            data = committed(tree, plan_revision(spec, head), ".wiki/measure.json")
            if data is None and not (tree / ".wiki/measure.json").exists() and not o.get("pre_measures"):
                return ""  # Legacy approvals may predate a committed plan.
            plan = strict((data or b"").decode("utf-8"))
        latest = pre_latest(o, head)
        missing = [e["id"] for e in plan.get("pre_measure", [])
                   if not preserved(folder / "pre-measure", e, latest.get(e["id"]))]
    except (AttributeError, KeyError, OSError, ValueError, TypeError, RecursionError):
        return "사전 측정 평가 기록을 확인할 수 없습니다."
    return "이 빌드의 사전 측정 평가 통과 기록이 필요합니다 — " + ", ".join(missing) if missing else ""
