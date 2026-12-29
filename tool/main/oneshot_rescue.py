"""Step 26 checkpoint-and-split. Preview uses only the recorded checkout and immutable Git objects."""

import hashlib
import json
import re
import stat
import subprocess
import time
from graphlib import TopologicalSorter
from pathlib import Path, PurePosixPath
from typing import Literal

from common import worktree_home
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict

from . import (adapter_file, oneshot, oneshot_build, oneshot_contract, oneshot_publish, oneshot_sheet, oneshot_slice,
               oneshot_spec, oneshot_storage, oneshot_switch, oneshot_worktree_env as provision, specs, work)
from .query import _lock as work_lock, hold

router = APIRouter()
BRANCH = "oneshot-initial-s1"
STOP_TIMEOUT = 15


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid")
    checkpoint: str = ""
    core: list[str] = []
    place: list[str] = []  # S2:path for a shared file or runner configuration
    add: list[str] = []
    drop: list[str] = []
    adopt_drift: bool = False


class Apply(Options):
    digest: str
    mode: Literal["now", "stop_and_apply"] = "now"
    turn: str = ""
    slice_merge: bool = True
    close_pr1: bool = True
    commit_dirty: bool = False


class Pause(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pause: bool
    turn: str = ""


def git(tree, *args):
    result = specs.sh(["git", "--no-optional-locks", *args], tree, 60)
    if result.returncode:
        raise ValueError(f"git {args[0]} — {specs.said(result)}")
    return result.stdout.rstrip("\r\n")


def inventory(tree, rev):
    rows = git(tree, "ls-tree", "-rz", rev).split("\0")
    return {name: info.split()[2] for row in rows if row for info, name in [row.split("\t", 1)]
            if info.startswith(("100644 ", "100755 "))}


def baselines(o, selected, tree, errors):
    measured = [m["head"] for m in o.get("measures") or [] if (m.get("owner") or {}).get("approve") and m.get("head")]
    choices = {"built_head": o.get("built_head"), "measure": measured[-1] if measured else "", "tests_head": o.get("tests_head")}
    reason, checkpoint = next(((k, v) for k, v in choices.items() if v), ("", ""))
    if selected:
        if selected not in [*choices.values(), *measured]:
            errors.append(f"기록에 없는 체크포인트 — {selected}")
        checkpoint, reason = selected, "owner"
    for key, rev in (("design_head", o.get("design_head")), ("tests_head", o.get("tests_head")), (reason, checkpoint)):
        if not re.fullmatch("[0-9a-f]{40,64}", rev or "") or specs.sh(
                ["git", "merge-base", "--is-ancestor", rev, "HEAD"], tree).returncode:
            errors.append(f"{key} — {rev or '커밋 없음'}")
    if not errors and specs.sh(["git", "merge-base", "--is-ancestor", o["tests_head"], checkpoint], tree).returncode:
        errors.append(f"tests_head {o['tests_head']} → {checkpoint}")
    return checkpoint, reason, list(dict.fromkeys(h for h in [*choices.values(), *measured] if h))


def monolithic(o):
    return not o.get("slices") and not o.get("rescue") and o.get("stage") in (
        "tests", "build", "measure", "review", "conflict")


def active_turn(spec):
    o, path = spec["oneshot"], spec["worktree"]
    run = work._runs.get(path)
    token = (o.get("inflight") or {}).get("turn") or ""
    live = run is not None and not run.done
    busy = oneshot_switch.ending(f"spec:{spec['repo']}", spec)
    return {"running": bool(o.get("working") or o.get("inflight") or live or busy),
            "working": o.get("working"), "turn": token, "pause_pending": bool(o.get("pause_for_rescue")),
            "can_stop": bool(live and token and getattr(run, "token", None) == token)}


def validate(spec, root, tree, errors):
    o = spec["oneshot"]
    if not monolithic(o):
        errors.append(f"단일 백엔드 실행이 아닙니다 — {o.get('stage')}")
    if not tree.is_dir() or oneshot_spec.own_tree(spec) != tree or git(tree, "branch", "--show-current") != oneshot.BRANCH:
        errors.append(f"oneshot-initial 작업트리 — {tree}")
        return
    if git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir") != git(
            root, "rev-parse", "--path-format=absolute", "--git-common-dir"):
        errors.append(f"다른 저장소 — {tree}")
    if (worktree_home(root) / BRANCH).exists() or git(root, "branch", "--list", BRANCH):
        errors.append(f"이미 있는 브랜치 또는 경로 — {BRANCH}")


def test_sources(tree, blobs):
    """Look up file-less nextest identities in the pinned blobs in one batch."""
    data = subprocess.run(["git", "cat-file", "--batch"], cwd=tree, timeout=60, capture_output=True, check=True,
                          input="".join(f"{oid}\n" for oid in blobs.values()).encode()).stdout
    index = {}
    offset = 0
    for path, oid in blobs.items():
        end = data.index(b"\n", offset)
        sha, kind, size = data[offset:end].decode().split()
        offset = end + 1 + int(size)
        if sha != oid or kind != "blob" or len(data) <= offset:
            raise ValueError(f"고정 파일을 읽지 못했습니다 — {path} {oid}")
        for token in set(re.findall(rb"\btest_[a-z0-9_]+\b", data[end + 1:offset].lower())):
            index.setdefault(token.decode(), []).append(path)
        offset += 1
    return index


def cases_by_file(tree, o, files, errors):
    tests = o["design"]["tests"]
    index = test_sources(tree, files)
    found = {f: [] for f in files}
    for case in o.get("cases") or []:
        cls, name, file = case
        matches = [t for t in tests if oneshot_contract.named(t["test_name"], name)]
        if len(matches) != 1:
            errors.append(f"{cls}::{name} — {file}")
            continue
        test = matches[0]
        paths = [oneshot_build.source(tree, file, o.get("runner_root", ""))] if file else index.get(test["test_name"].lower(), [])
        if len(paths) > 1:
            paths = [p for p in paths if PurePosixPath(p).stem in re.split(r"\W+", cls)]
        if len(paths) != 1 or paths[0] not in found:
            errors.append(f"{cls}::{name} — {file or index.get(test['test_name'], [])}")
            continue
        found[paths[0]].append((case, test))
    return found


def groups(design, core):
    modules = {m["id"]: m for m in design.get("modules") or design["api"]}
    graph = {i: [d for d in oneshot_slice._links(m) if d in modules] for i, m in modules.items()}
    ordered = list(TopologicalSorter(graph).static_order())
    core = core or ordered[:1]
    if not core or set(core) - modules.keys() or len(set(core)) != len(core):
        raise ValueError(f"핵심 모듈을 확인하세요 — {core}")
    rows = [[i for i in ordered if i in core], *([i] for i in ordered if i not in core)]
    owner = {i: f"S{n}" for n, group in enumerate(rows, 1) for i in group}
    return slice_rows(rows, owner, modules, graph)


def slice_rows(rows, owner, modules, graph):
    result = {}
    for n, group in enumerate(rows, 1):
        deps = {owner[d] for i in group for d in graph[i] if d not in group}
        reqs = {d for i in group for d in modules[i]["depends_on"] if d.startswith("R")}
        sid = f"S{n}"
        result[sid] = {"id": sid, "modules": group, "walking_skeleton": n == 1,
                       "title": " · ".join(modules[i].get("name") or modules[i].get("does") or i for i in group),
                       "depends_on": sorted(deps) or (["S1"] if n > 1 else []), "requirements": sorted(reqs),
                       "tests": [], "cases": [], "contract": []}
    return result


def destination(rows, deps):
    # Match `oneshot_slice._core_tests` (PR #670): place a test on the earliest slice whose
    # available modules (own + transitive `depends_on`) satisfy every module `deps` names.
    # Fall back to the first matching slice when a shared file spans unrelated sibling slices.
    modules = {m for row in rows.values() for m in row["modules"]}
    required = deps.intersection(modules)
    if required:
        available = oneshot_slice.available_modules(list(rows.values()))
        if owner := next((sid for sid, ready in available.items() if required <= ready), None):
            return owner
    return next((sid for sid, row in rows.items() if deps.intersection(row["modules"])), "S1")


def assign(rows, files, options, errors):
    placements = {}
    for value in options.place:
        sid, _, path = value.partition(":")
        if sid not in rows or path not in files or path in placements:
            errors.append(f"계약 파일 배치 — {value}")
            continue
        placements[path] = sid
    for path, pairs in files.items():
        deps = {d for _, t in pairs for d in t["depends_on"]}
        row = rows[placements.setdefault(path, destination(rows, deps))]
        row["contract"].append(path)
        row["cases"].extend(c for c, _ in pairs)
        row["tests"] = sorted(set(row["tests"]) | {t["id"] for _, t in pairs})
        row["requirements"] = sorted(set(row["requirements"]) | {i for i in deps if i.startswith("R")})
    return placements


def assign_missing(rows, tests, warnings, errors):
    ids = [i for row in rows.values() for i in row["tests"]]
    for test in tests:
        if ids.count(test["id"]) > 1:
            errors.append(f"여러 조각에 중복된 테스트 — {test['id']}")
        elif test["id"] not in ids:
            warnings["unassigned_tests"].append(test["id"])
            rows[destination(rows, set(test["depends_on"]))]["tests"].append(test["id"])


def smoke_matches(row, stage):
    # Match whole identifiers across "Watch session", watch_session and src/watch-session/**.
    def words(text):
        return re.findall(r"[^\W_]+", text.casefold())

    labels = [words(label) for label in [*row["modules"], *row["title"].split(" · ")]]
    for text in [stage["id"], *stage.get("owns", [])]:
        tokens = words(text)
        for label in labels:
            if label and any(tokens[i:i + len(label)] == label for i in range(len(tokens))):
                return True
    return False


def verify(rows, plan, spec):
    design = spec["oneshot"]["design"]
    stages = (plan.get("smoke") or {}).get("stages", [])
    metrics = {r for m in plan.get("metrics", []) for r in m["requirements"]}
    owned = {r for row in rows.values() for r in row["requirements"]}
    for row in rows.values():
        # Keep explicit ownership. Assign indirect requirements to the first slice that reaches them.
        lane = {"design": design, "slices": [row], "active_slice": row["id"]}
        part, _ = oneshot_slice.part({**spec, "oneshot": lane})
        reached = oneshot_sheet.reached_requirements(part, spec["requirements"])
        row["requirements"] = sorted(set(row["requirements"]) | (reached - owned)) or sorted(reached)
        owned.update(row["requirements"])
        smoke = [s["id"] for s in stages if smoke_matches(row, s)]
        deferred = {d for t in design["tests"] if t["id"] in row["tests"] and t.get("after_measure")
                    for d in t["depends_on"] if d.startswith("R")}
        row["verify"] = {"smoke": smoke, "measure": sorted(deferred | metrics.intersection(row["requirements"]))}
    return stages


def core_files(rows, files, stages, options, errors):
    core = rows["S1"]
    required = {f for f in files if f.startswith("docs/design/")} | set(core["contract"])
    follow = {p for sid, s in rows.items() if sid != "S1" for p in s["contract"]}
    selected = set(options.add)
    contracts = required | follow
    for stage in stages:
        if stage["id"] in core["verify"]["smoke"]:
            group = selected
        elif any(stage["id"] in row["verify"]["smoke"] for row in list(rows.values())[1:]):
            group = follow
        else:
            continue
        group.update(f for f in files if f not in contracts and any(PurePosixPath(f).full_match(p) for p in stage["owns"]))
    required.update((provision.CORE & files.keys()) - follow)
    chosen = required | (selected - set(options.drop))
    errors.extend(sorted((set(options.drop) - files.keys()) | (set(options.add) & set(options.drop))))
    errors.extend(sorted((chosen & follow) | (chosen - files.keys()) | (set(options.drop) & required)))
    return sorted(chosen)


def partition(spec, tree, options, result):
    o, checkpoint = spec["oneshot"], result["checkpoint"]
    warnings, errors = result["warnings"], result["blockers"]
    files = inventory(tree, checkpoint)
    result["available_files"] = sorted(files)
    pinned = inventory(tree, o["tests_head"])
    if not o.get("contract"):
        errors.append("contract")
    blobs = {}
    for path in o.get("contract") or []:
        if path not in pinned or path not in files or path in blobs:
            errors.append(f"{path} — {o['tests_head']} / {checkpoint}")
            continue
        if pinned[path] != files[path]:
            warnings["blob_diffs"].append(path)
        blobs[path] = files[path]
    if not o.get("runner") or not o.get("gate"):
        errors.append("runner / gate")
    if not any(p.startswith("docs/design/") for p in files):
        errors.append(f"docs/design/ — {checkpoint}")
    rows = groups(o["design"], options.core)
    pairs = cases_by_file(tree, o, blobs, warnings["unmapped_cases"])
    result["placements"] = assign(rows, pairs, options, errors)
    assign_missing(rows, o["design"]["tests"], warnings, errors)
    drift = warnings["blob_diffs"] + warnings["unmapped_cases"] + warnings["unassigned_tests"]
    result["needs_repin"] = bool(drift)
    if drift and not options.adopt_drift:
        errors.append("체크포인트의 계약을 다시 고정해야 합니다 — " + ", ".join(drift))
    plan = json.loads(git(tree, "show", f"{checkpoint}:.wiki/measure.json")) if ".wiki/measure.json" in files else {}
    stages = verify(rows, plan, spec)
    result.update(core=rows["S1"], follow_ups=list(rows.values())[1:],
                  files=core_files(rows, files, stages, options, errors))
    ordered = ordered_slices(rows, o["design"], spec["requirements"])
    result.update(core=ordered[0], follow_ups=ordered[1:])


def ordered_slices(rows, design, requirements):
    plain = [{k: v for k, v in row.items() if k not in ("contract", "cases", "tests")} for row in rows.values()]
    slices = oneshot_sheet._slices({"slices": plain})
    oneshot_sheet.slices_checked({**design, "slices": slices}, requirements)
    return [{**rows[s["id"]], **s} for s in slices]


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def file_state(path):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(mode):
        return mode, str(path.readlink())
    if not stat.S_ISREG(mode):
        raise ValueError(str(path))
    with path.open("rb") as stream:
        return mode, hashlib.file_digest(stream, "sha256").hexdigest()


def dirty_snapshot(tree):
    raw = git(tree, "-c", "core.quotepath=off", "status", "--porcelain", "--no-renames", "-z", "-uall")
    entries = [e for e in raw.split("\0")[:-1]
               if len(e) >= 4 and not specs._is_ignored_status(tree, e[:2], e[3:])]
    try:
        # Staging changes the status columns, but must preserve the exact paths and contents.
        return entries, digest({entry[3:]: file_state(tree / entry[3:]) for entry in entries})
    except (ValueError, OSError):
        return entries, ""   # Unreadable files still allow a split that leaves the checkout untouched.


def preview(spec, root, options):
    tree = Path(spec["worktree"]).resolve()
    o, errors = spec["oneshot"], []
    design = o.get("design") or {}
    warnings = {"dirty": [], "blob_diffs": [], "unmapped_cases": [], "unassigned_tests": []}
    result = {"blockers": errors, "active_turn": active_turn(spec), "checkpoints": [], "warnings": warnings,
              "modules": [m["id"] for m in design.get("modules") or design.get("api") or []],
              "available_files": [], "placements": {}, "needs_repin": False,
              "defaults": {"slice_merge": True, "close_pr1": bool(o.get("pr1"))}}
    dirty = ""
    try:
        validate(spec, root, tree, errors)
        if not tree.is_dir():
            raise ValueError(str(tree))
        warnings["dirty"], dirty = dirty_snapshot(tree)
        if base := spec.get("start_head"):
            if not re.fullmatch("[0-9a-f]{40,64}", base) or specs.sh(
                    ["git", "merge-base", "--is-ancestor", base, "refs/heads/main"], tree).returncode:
                errors.append(f"start_head — {base}")
        checkpoint, reason, choices = baselines(o, options.checkpoint, tree, errors)
        result.update(checkpoint=checkpoint, reason=reason, checkpoints=choices, head=git(tree, "rev-parse", "HEAD"),
                      base=git(root, "rev-parse", "refs/heads/main"))
        if not errors:
            partition(spec, tree, options, result)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError) as exc:
        errors.append(str(exc))
    # Closing a turn charges spend, clears grants and changes its stop. Bind the split and its inputs.
    inputs = {k: o.get(k) for k in ("run", "stage", "design", "design_head", "tests_head", "built_head", "cases",
                                    "contract", "runner", "runner_root", "runner_config", "review_runner", "review_cases",
                                    "after_measure_runner", "case_runner", "gate", "pr1")}
    structure = {k: v for k, v in result.items() if k not in ("active_turn", "warnings", "blockers")}
    payload = [spec["repo"], spec["worktree"], spec.get("start_head"), spec.get("requirements"), inputs, structure]
    result["digest"] = digest(payload) + "." + dirty
    return result


def checkpoint_core(tree, plan, gate):
    files = plan["files"]
    for start in range(0, len(files), 32):
        git(tree, "--literal-pathspecs", "checkout", plan["checkpoint"], "--", *files[start:start + 32])
    source = plan["checkpoint"] if provision.ADAPTER in files else plan["base"]
    plan["adapter_blob"] = provision.reconcile(tree, gate, adapter_file.adapter_text, commit=False, source=source)
    git(tree, "commit", "-m", "Checkpoint the verified core on Slice 1")
    return git(tree, "rev-parse", "HEAD")


def verify_checkpoint(tree, plan, head):
    actual = inventory(tree, head)
    expected = inventory(tree, plan["base"])
    source = inventory(tree, plan["checkpoint"])
    expected.update({p: source[p] for p in plan["files"]})
    if blob := plan.get("adapter_blob"):
        expected[provision.ADAPTER] = blob
    if actual != expected or git(tree, "rev-parse", f"{head}^") != plan["base"] or specs.dirty(tree):
        raise ValueError(f"체크포인트 파일을 확인하세요 — {tree}")


def discard_checkpoint(root, tree, plan, head, branched):
    # A failed checkout or commit can leave staged checkpoint blobs. Never discard other edits.
    args = ["worktree", "remove"]
    if (git(tree, "rev-parse", "HEAD") != head
            or git(tree, "branch", "--show-current") != (BRANCH if branched else "")
            or any(entry[1] != " " for entry in dirty_snapshot(tree)[0])):
        raise ValueError(f"복구 작업트리가 변경됐습니다 — {tree}")
    diff = ["diff", "--cached", "--no-renames", "--name-only", "-z"]
    staged = set(git(tree, *diff, "HEAD").split("\0")) - {""}
    if staged:
        if plan.get("adapter_blob") and git(tree, "rev-parse", ":" + provision.ADAPTER) == plan["adapter_blob"]:
            staged.discard(provision.ADAPTER)
        if (head != plan["base"] or staged - set(plan["files"])
                or staged.intersection(git(tree, *diff, plan["checkpoint"]).split("\0"))):
            raise ValueError(f"복구용 파일과 다른 변경이 있습니다 — {tree}")
        args.append("--force")
    release = hold(work._busy, work_lock, str(tree), "작업트리가 사용 중입니다", kind="turn")
    try:
        work.drop_sessions(tree)
        git(root, *args, str(tree))
    finally:
        release()
    if branched:
        git(root, "update-ref", "-d", f"refs/heads/{BRANCH}", head)


def migrate(spec, root, plan, body):
    tree = worktree_home(root) / BRANCH
    head, branched = plan["base"], False
    git(root, "worktree", "add", "--detach", str(tree), head)
    try:
        head = checkpoint_core(tree, plan, spec["oneshot"]["gate"])
        verify_checkpoint(tree, plan, head)
        git(tree, "switch", "-c", BRANCH)
        branched = True
        return save_checkpoint(spec, plan, tree, head, body)
    except Exception:
        # The atomic spec write can succeed before its notification fails.
        try:
            if branched and oneshot_spec.raw(spec["repo"])["oneshot"].get("rescue"):
                specs.save(spec)
        finally:
            if not branched or oneshot_spec.raw(spec["repo"]) == spec:
                discard_checkpoint(root, tree, plan, head, branched)
        raise


def save_checkpoint(spec, plan, tree, head, body):
    o = spec["oneshot"]
    proposed = [plan["core"], *plan["follow_ups"]]
    slices = oneshot_slice.plan(proposed, spec)
    for row, suggestion in zip(slices, proposed):
        row.update(contract=suggestion["contract"], tests=suggestion["tests"])
    first = slices[0]
    first.update(worktree=str(tree), branch=BRANCH, head=head, tests_head=head, base=plan["base"],
                 slice_base=plan["base"], stage="build", status="active", working="build",
                 cases=plan["core"]["cases"], runner=o["runner"], runner_root=o.get("runner_root", ""),
                 gate={"command": o["gate"], "passed": False})
    # A monolithic selector may name files moved to a later slice. Revalidate the commands in the core.
    repin = bool(o.get("review_runner") or o.get("after_measure_runner") or o.get("case_runner"))
    if body.adopt_drift or repin:
        first.update(stage="tests", working="tests", tests_head="", cases=[])
    choice = {"run": o["run"], "rescue": True, "at": time.time()}
    rescue = {"at": choice["at"], "from_head": plan["checkpoint"], "from_tests_head": o["tests_head"],
              "close_pr1": body.close_pr1, "adopt_drift": body.adopt_drift, "repin_runner": repin,
              "design_head": o["design_head"], "core": first["id"], "follow_ups": [s["id"] for s in slices[1:]],
              "monolith": {"branch": oneshot.BRANCH, "head": plan["head"], "pr1": o.get("pr1")},
              "preserved": {k: len(source.get(k) or []) for source, k in
                            [(o, "reviews"), (o, "measures"), (spec, "escalations")]}}
    return oneshot_spec.saved(spec["repo"], oneshot={
        "stage": first["stage"], "working": None, "stopped": None, "pr1": None, "pause_for_rescue": False,
        "active_slice": first["id"], "slices": slices, "rescue": rescue,
        "auto_merge": choice if body.slice_merge else None,
        "slice_merge": None if body.slice_merge else {**choice, "auto_merge": False}})


@router.get("/api/oneshot/spec/{repo}/rescue")
def inspect(repo: str, options: Options = Query()):
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
    return preview(spec, Path(specs.channels.repo_for(repo)), options)


@router.post("/api/oneshot/spec/{repo}/rescue/pause")
def pause(repo: str, body: Pause):
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        if not monolithic(o) or body.pause and not (o.get("working") or o.get("inflight")):
            raise HTTPException(409, "진행 중인 단일 백엔드 작업이 아닙니다.")
        if body.turn and body.turn != active_turn(spec)["turn"]:
            raise HTTPException(409, "작업 턴이 바뀌었습니다.")
        return oneshot_spec.view(oneshot_spec.saved(repo, oneshot={"pause_for_rescue": body.pause}))


def confirmed(spec, root, body):
    plan = preview(spec, root, body)
    if plan["blockers"]:
        raise HTTPException(409, plan["blockers"])
    if not re.fullmatch(r"[0-9a-f]{64}\.(?:[0-9a-f]{64})?", body.digest) or (
            body.digest.partition(".")[0] != plan["digest"].partition(".")[0]):
        raise HTTPException(409, "실행 기록이나 체크포인트가 바뀌었습니다. 다시 확인하세요.")
    if body.commit_dirty and (body.digest != plan["digest"] or body.digest.endswith(".")):
        raise HTTPException(409, "커밋할 파일이 바뀌었거나 읽을 수 없습니다. 다시 확인하세요.")
    return plan


def stop_turn(repo, root, body):
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        plan = confirmed(spec, root, body)
        active = plan["active_turn"]
        if not active["can_stop"] or active["turn"] != body.turn:
            raise HTTPException(409, "화면의 작업 턴이 지금 도는 턴이 아닙니다.")
        path = spec["worktree"]
        run = work._runs.get(path)
        if getattr(run, "token", None) != body.turn or run.done:
            raise HTTPException(409, "작업 턴이 바뀌었습니다.")
        stop = work.Stop(path=path, turn=run.turn)
    # Both work.stop's save barrier and Turn.closing can need the spec lock.
    try:
        work.stop(stop)
    except HTTPException as exc:
        raise HTTPException(409, "작업 턴이 바뀌었습니다.") from exc
    deadline = time.monotonic() + STOP_TIMEOUT
    while time.monotonic() < deadline:
        current = oneshot_spec.spec_of(repo)
        active = active_turn(current)
        if active["turn"] and active["turn"] != body.turn:
            raise HTTPException(409, "작업 턴이 바뀌었습니다.")
        if not active["running"]:
            return
        time.sleep(0.05)
    raise HTTPException(409, "작업 턴이 아직 끝나지 않았습니다. 잠시 뒤 다시 확인하세요.")


def commit_changes(tree, plan):
    entries, expected = dirty_snapshot(tree)
    if not expected or expected != plan["digest"].partition(".")[2] or entries != plan["warnings"]["dirty"]:
        raise HTTPException(409, "커밋할 파일이 바뀌었습니다.")
    paths = [entry[3:] for entry in entries if entry[1] != " "]
    for start in range(0, len(paths), 32):
        git(tree, "--literal-pathspecs", "add", "-A", "--", *paths[start:start + 32])
    staged, actual = dirty_snapshot(tree)
    if actual != expected or any(entry[1] != " " for entry in staged):
        raise HTTPException(409, "커밋할 파일이 바뀌었습니다.")
    git(tree, "commit", "-m", "WIP: Preserve monolithic work before splitting backend slices")
    return git(tree, "rev-parse", "HEAD")


def cut(spec, root, plan, body):
    tree = Path(spec["worktree"])
    release = hold(work._busy, work_lock, spec["worktree"], "작업트리가 사용 중입니다", kind="turn")
    try:
        if (oneshot_spec.raw(spec["repo"]) != spec or git(tree, "rev-parse", "HEAD") != plan["head"]
                or git(tree, "branch", "--show-current") != oneshot.BRANCH
                or git(root, "rev-parse", "refs/heads/main") != plan["base"]):
            raise HTTPException(409, "실행 기록이나 작업트리가 바뀌었습니다.")
        if body.commit_dirty and plan["warnings"]["dirty"]:
            plan["head"] = commit_changes(tree, plan)
        migrate(spec, root, plan, body)
        oneshot_storage.retire_caches(specs, root, tree)
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise HTTPException(409, str(exc)) from exc
    finally:
        release()


@router.post("/api/oneshot/spec/{repo}/rescue")
def apply(repo: str, body: Apply):
    spec = oneshot_spec.spec_of(repo)
    root = Path(specs.channels.repo_for(spec["repo"]))
    if body.mode == "stop_and_apply":
        stop_turn(repo, root, body)
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        plan = confirmed(spec, root, body)
        if active_turn(spec)["running"] or (body.mode == "now" and body.turn):
            raise HTTPException(409, "작업 턴이 진행 중이거나 바뀌었습니다.")
        cut(spec, root, plan, body)
    with oneshot_slice.at("S1"):
        try:
            oneshot_publish.published(repo)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            oneshot_spec.store(repo).stop("block", str(exc))
        else:
            oneshot_build.resume(repo)
    return oneshot_spec.view(oneshot_spec.raw(repo))
