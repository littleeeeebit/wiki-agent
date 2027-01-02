"""Owner approval and the current build's required measurement evidence."""

import hashlib
import stat
import subprocess
from pathlib import Path

from common import process

from .oneshot_evidence_files import committed, plain, strict
from . import oneshot_measure_scope, oneshot_slice, oneshot_exclusions as exclusions
from .oneshot_slice import is_no_change_merge as is_no_change_merge


def _is_non_production(path: str, contract: set[str], runner_config: set[str]) -> bool:
    if path.startswith("docs/design/") or path == ".wiki/adapter.toml":
        return True
    if path.startswith((".wiki/", "scripts/")) or oneshot_slice.is_build_config(path):
        return False
    return path in contract and path not in runner_config


def production_changed(tree: Path, base: str, head: str, contract=(), runner_config=()) -> bool:
    """True when `base..head` touches anything outside design docs, adapter metadata or pinned test files."""

    if not (base and head) or not tree.is_dir():
        return True
    try:
        done = subprocess.run(["git", "-c", "core.quotepath=off", "diff", "--name-only", "--no-renames", "-z", base, head],
                              cwd=tree, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=60, **process.background_options())
    except (OSError, subprocess.SubprocessError):
        return True
    if done.returncode:
        return True
    contract_set, config_set = {str(p) for p in contract or ()}, {str(p) for p in runner_config or ()}
    return any(not _is_non_production(p, contract_set, config_set) for p in done.stdout.split("\0") if p)


def _is_ancestor(tree: Path, ancestor: str, head: str) -> bool:
    try:
        done = subprocess.run(["git", "merge-base", "--is-ancestor", ancestor, head], cwd=tree,
                              capture_output=True, timeout=30, **process.background_options())
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def zero_diff(tree: Path, base: str, head: str) -> bool:
    """True when `head` adds zero commits and zero file changes over `base`."""

    if not (base and head) or not tree.is_dir():
        return False
    try:
        opts = dict(cwd=tree, capture_output=True, text=True, timeout=30, **process.background_options())
        ahead = subprocess.run(["git", "rev-list", "--count", f"{base}..{head}"], **opts)
        diff = subprocess.run(["git", "diff", "--quiet", base, head], **opts)
    except (OSError, subprocess.SubprocessError):
        return False
    return ahead.returncode == 0 and ahead.stdout.strip() == "0" and diff.returncode == 0


def zero_diff_fix(spec: dict, tree: Path | None = None, head: str = "") -> bool:
    s = oneshot_slice.current(spec)
    if not s.get("resume_slice") or (s.get("pr") or {}).get("number"):
        return False
    path = tree or s.get("worktree") or spec.get("worktree")
    return bool(path and zero_diff(Path(path), s.get("slice_base") or "", head or s.get("head") or ""))


def zero_diff_fix_skips_measure(spec: dict, tree: Path | None = None, head: str = "") -> bool:
    return not spec["oneshot"].get("source_exclusions") and zero_diff_fix(spec, tree, head) and not oneshot_measure_scope.is_measurement_fix(spec)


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
    if record.get("violations"):
        return "실측 시나리오 위반을 해결한 뒤 다시 측정해야 합니다."
    if not exclusions.current(o, record):
        return "프로젝트 제외 규칙이 바뀌었습니다. 새 빌드의 실측과 주인 확인이 필요합니다."
    due = deferred(o)
    if not due:
        return ""
    proven = {(tuple(pin), episode["id"]) for episode in record.get("episodes") or []
              if episode.get("ok") and episode.get("contracts_passed") for pin in episode.get("contracts") or []}
    if record.get("head") != o.get("built_head") or record.get("tests_head") != o.get("tests_head") or due.items() - proven:
        return "이 빌드의 실측 후 계약 검사 통과 기록이 필요하다"
    return ""


def build_fix_source(o: dict, sid: str) -> dict | None:
    """The merged slice's latest actual verdict, skipping later automatic replays."""
    target = oneshot_slice.find({"oneshot": o}, sid)
    if target.get("status") != "merged":
        return None
    last = next((m for m in reversed(target.get("measures") or [])
                 if m.get("owner") and not m["owner"].get("reused_from")), None)
    return last if last and last["owner"].get("approve") is True and exclusions.current(o, last) else None


def owner_approval(o: dict) -> dict | None:
    """Project revisions require a decision on the actual measured version."""
    last = next((m for m in reversed(o.get("measures") or []) if m.get("owner")), None)
    if (o.get("revision") or (o.get("build_repair") or {}).get("kind") == "review") and last and last.get("head") != o.get("built_head"):
        return None
    if not last or last["owner"].get("approve") is not True or not exclusions.current(o, last):
        return None
    source = last["owner"].get("reused_from") or {}
    if source.get("reason") == "build_fix_pass":
        approved = build_fix_source(o, source.get("slice"))
        if (last.get("head") != o.get("built_head") or not approved
                or any(approved.get(k) != source.get(k) for k in ("head", "n"))):
            return None
        return approved
    return last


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
    if active.get("resume_slice") and not active.get("revision"):
        return oneshot_slice.find(spec, active["slice"])["merge"]["commit"]
    return head


def pre_latest(o, head):
    return {r["id"]: r for r in o.get("pre_measures") or [] if r["head"] == head and exclusions.current(o, r)}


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


def _part_scope(spec: dict, s: dict) -> tuple[set[str], set[str]]:
    part_design, _ = oneshot_slice.part(spec)
    calls = {str(x["id"]) for x in part_design.get("outside") or [] if isinstance(x, dict) and x.get("id")}
    direct_reqs = {str(d) for sec in ("modules", "api") for it in part_design.get(sec) or []
                   if isinstance(it, dict) for d in it.get("depends_on") or [] if str(d).startswith("R")}
    return calls, direct_reqs | {str(r) for r in s.get("requirements") or []}


def _entry_in_scope(entry: dict, calls: set[str], reqs: set[str]) -> bool:
    return bool((set(entry.get("calls") or []) & calls) or (set(entry.get("requirements") or []) & reqs))


def slice_pre_measures(spec: dict, plan: dict | None) -> list[dict]:
    """`pre_measure` entries that belong to the active slice; rescued core before any merge keeps all entries."""

    entries = list((plan or {}).get("pre_measure") or [])
    s = oneshot_slice.current(spec)
    if not s or not entries:
        return entries
    rescue = (spec.get("oneshot") or {}).get("rescue") or {}
    if rescue and not oneshot_slice.merged(spec) and (not rescue.get("core") or s.get("id") == rescue.get("core")):
        return entries
    calls, reqs = _part_scope(spec, s)
    return [e for e in entries if _entry_in_scope(e, calls, reqs)]


def _covers_requirements(rec: dict, needed: set[str]) -> bool:
    passed = {str(r) for met in rec.get("metrics") or [] if met.get("ok") for r in met.get("requirements") or []}
    return needed <= passed


def _merged_candidate(spec: dict, s: dict, tree: Path, head: str, m: dict, needed: set[str]):
    commit = str((m.get("merge") or {}).get("commit") or "")
    mhead = str(m.get("head") or "")
    if not (commit and mhead and _is_ancestor(tree, commit, head)):
        return None
    rec, app = measured(m, mhead), owner_approval(m)
    if not (rec and app and _covers_requirements(rec, needed)):
        return None
    if not all(exclusions.current(spec["oneshot"], r) for r in (rec, app)):
        return None
    if production_changed(tree, commit, head, s.get("contract") or [], s.get("runner_config") or []):
        return None
    return m, rec, app


def reusable_measurement(spec: dict, tree: Path, head: str) -> tuple[dict, dict, dict] | None:
    """Return `(merged_slice, passed_record, approval_record)` when an ancestor merged slice already verified it."""

    s = oneshot_slice.current(spec)
    if not s or s.get("resume_slice") or not oneshot_slice.verifying(spec) or deferred(spec.get("oneshot") or {}):
        return None
    needed = {str(r) for r in (s.get("verify") or {}).get("measure") or []}
    if not needed:
        return None
    for m in reversed(oneshot_slice.merged(spec)):
        if found := _merged_candidate(spec, s, tree, head, m, needed):
            return found
    return None


def _reusable_pre_measure(spec: dict, tree: Path | None, head: str, folder: Path, entry: dict) -> bool:
    s = oneshot_slice.current(spec)
    if not (s and tree and tree.is_dir()):
        return False
    if s.get("resume_slice") and not zero_diff_fix(spec, tree, head):
        return False
    for m in reversed(oneshot_slice.merged_parts(spec)):
        commit = str((m.get("merge") or {}).get("commit") or "")
        mhead = str(m.get("head") or "")
        if not (commit and mhead and _is_ancestor(tree, commit, head)):
            continue
        if production_changed(tree, commit, head, s.get("contract") or [], s.get("runner_config") or []):
            continue
        merged_folder = folder.parent / f"spec-{spec['repo']}-{m['id']}"
        previous = pre_latest(m, mhead).get(entry["id"])
        if exclusions.current(spec["oneshot"], previous or {}) and preserved(merged_folder / "pre-measure", entry, previous):
            return True
    return False


def pre_problem(spec, folder, plan=None):
    """Recheck on review entry too, including after a repair or a server restart."""
    o = oneshot_slice.reading(spec)
    head = o.get("built_head")
    raw_tree = oneshot_slice.current(spec).get("worktree") or spec.get("worktree") or ""
    tree = Path(raw_tree) if raw_tree else None
    try:
        if plan is None:
            data = committed(tree, plan_revision(spec, head), ".wiki/measure.json")
            if data is None and not (tree / ".wiki/measure.json").exists() and not o.get("pre_measures"):
                return ""  # Legacy approvals may predate a committed plan.
            plan = strict((data or b"").decode("utf-8"))
        entries = slice_pre_measures(spec, plan)
        latest = pre_latest(o, head)
        missing = [e["id"] for e in entries
                   if not preserved(folder / "pre-measure", e, latest.get(e["id"]))
                   and not _reusable_pre_measure(spec, tree, head, folder, e)]
    except (AttributeError, KeyError, OSError, ValueError, TypeError, RecursionError):
        return "사전 측정 평가 기록을 확인할 수 없습니다."
    return "이 빌드의 사전 측정 평가 통과 기록이 필요합니다 — " + ", ".join(missing) if missing else ""
