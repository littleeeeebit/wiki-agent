"""Step 26 checkpoint-and-split. Preview uses only the recorded checkout and immutable Git objects."""

import hashlib
import json
import re
import subprocess
import time
from graphlib import TopologicalSorter
from pathlib import Path, PurePosixPath

from common import worktree_home
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict

from . import (oneshot, oneshot_build, oneshot_contract, oneshot_publish, oneshot_sheet, oneshot_slice,
               oneshot_spec, specs, work)
from .query import _lock as work_lock, hold

router = APIRouter()
BRANCH = "oneshot-initial-s1"


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid")
    checkpoint: str = ""
    core: list[str] = []
    place: list[str] = []  # S2:path for a shared file or runner configuration
    add: list[str] = []
    drop: list[str] = []


class Apply(Options):
    digest: str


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
    return checkpoint, reason


def validate(spec, root, tree, errors):
    o = spec["oneshot"]
    if o.get("slices") or o.get("rescue") or o.get("stage") not in ("tests", "build", "measure", "review", "conflict"):
        errors.append(f"단일 백엔드 실행이 아닙니다 — {o.get('stage')}")
    worker = oneshot._workers.get(f"spec:{spec['repo']}")
    if o.get("working") or o.get("inflight") or worker and worker.is_alive():
        errors.append(f"진행 중 — {o.get('working') or o.get('inflight') or worker.name}")
    if any(Path(path).resolve() == tree for path in list(work._busy)):
        errors.append(f"사용 중 — {tree}")
    if not tree.is_dir() or oneshot_spec.own_tree(spec) != tree or git(tree, "branch", "--show-current") != oneshot.BRANCH:
        errors.append(f"oneshot-initial 작업트리 — {tree}")
        return
    if git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir") != git(
            root, "rev-parse", "--path-format=absolute", "--git-common-dir"):
        errors.append(f"다른 저장소 — {tree}")
    errors.extend(git(tree, "-c", "core.quotepath=false", "status", "--porcelain", "-uall").splitlines())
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
    for case in o["cases"]:
        cls, name, file = case
        matches = [t for t in tests if oneshot_contract.named(t["test_name"], name)]
        if len(matches) != 1:
            errors.append(f"{cls}::{name} — {file}")
            continue
        test = matches[0]
        paths = [oneshot_build.source(tree, file, o.get("runner_root", ""))] if file else index.get(test["test_name"], [])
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


def assign(rows, files, options, errors):
    placements = {}
    for value in options.place:
        sid, _, path = value.partition(":")
        if sid not in rows or path not in files or path in placements:
            errors.append(value)
        placements[path] = sid
    for path, pairs in files.items():
        deps = {d for _, t in pairs for d in t["depends_on"]}
        targets = [sid for sid, row in rows.items() if deps.intersection(row["modules"])]
        if len(targets) == 1:
            if path in placements and placements[path] != targets[0]:
                errors.append(f"{path} — {targets[0]}")
            sid = targets[0]
        elif path in placements:
            sid = placements[path]
        else:
            errors.append(f"{path} — 조각 지정 필요 {targets}")
            continue
        row = rows[sid]
        row["contract"].append(path)
        row["cases"].extend(c for c, _ in pairs)
        row["tests"] = sorted(set(row["tests"]) | {t["id"] for _, t in pairs})
        row["requirements"] = sorted(set(row["requirements"]) | {i for i in deps if i.startswith("R")})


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
        labels = {name.lower() for name in [*row["modules"], *row["title"].split(" · ")]}
        smoke = [s["id"] for s in stages if s["id"].lower() in labels]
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
    chosen = required | (selected - set(options.drop))
    errors.extend(sorted((chosen & follow) | (chosen - files.keys()) | (set(options.drop) & required)))
    return sorted(chosen)


def partition(spec, tree, checkpoint, options, errors):
    o = spec["oneshot"]
    files = inventory(tree, checkpoint)
    pinned = inventory(tree, o["tests_head"])
    if not o.get("contract") or not o.get("cases"):
        errors.append("contract / cases")
    blobs = {}
    for path in o["contract"]:
        if path not in pinned or path not in files or pinned[path] != files[path] or path in blobs:
            errors.append(f"{path} — {o['tests_head']} / {checkpoint}")
        else:
            blobs[path] = pinned[path]
    if not o.get("runner") or not o.get("gate"):
        errors.append("runner / gate")
    if not any(p.startswith("docs/design/") for p in files):
        errors.append(f"docs/design/ — {checkpoint}")
    rows = groups(o["design"], options.core)
    assign(rows, cases_by_file(tree, o, blobs, errors), options, errors)
    ids = [i for row in rows.values() for i in row["tests"]]
    errors.extend(t["id"] for t in o["design"]["tests"] if ids.count(t["id"]) != 1)
    plan = json.loads(git(tree, "show", f"{checkpoint}:.wiki/measure.json")) if ".wiki/measure.json" in files else {}
    stages = verify(rows, plan, spec)
    chosen = core_files(rows, files, stages, options, errors)
    return ordered_slices(rows, o["design"], spec["requirements"]), chosen


def ordered_slices(rows, design, requirements):
    plain = [{k: v for k, v in row.items() if k not in ("contract", "cases", "tests")} for row in rows.values()]
    slices = oneshot_sheet._slices({"slices": plain})
    oneshot_sheet.slices_checked({**design, "slices": slices}, requirements)
    return [{**rows[s["id"]], **s} for s in slices]


def preview(spec, root, options):
    tree = Path(spec["worktree"]).resolve()
    errors = []
    result = {"blockers": errors}
    try:
        validate(spec, root, tree, errors)
        if not tree.is_dir():
            raise ValueError(str(tree))
        if base := spec.get("start_head"):
            if not re.fullmatch("[0-9a-f]{40,64}", base) or specs.sh(
                    ["git", "merge-base", "--is-ancestor", base, "refs/heads/main"], tree).returncode:
                errors.append(f"start_head — {base}")
        checkpoint, reason = baselines(spec["oneshot"], options.checkpoint, tree, errors)
        result.update(checkpoint=checkpoint, reason=reason, head=git(tree, "rev-parse", "HEAD"),
                      base=git(root, "rev-parse", "refs/heads/main"))
        if not errors:
            rows, files = partition(spec, tree, checkpoint, options, errors)
            result.update(core=rows[0], follow_ups=rows[1:], files=files)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError) as exc:
        errors.append(str(exc))
    result["digest"] = hashlib.sha256(json.dumps([spec, result], sort_keys=True).encode()).hexdigest()
    return result


def checkpoint_core(tree, plan):
    files = plan["files"]
    for start in range(0, len(files), 32):
        git(tree, "--literal-pathspecs", "checkout", plan["checkpoint"], "--", *files[start:start + 32])
    git(tree, "commit", "-m", "Checkpoint the verified core on Slice 1")
    return git(tree, "rev-parse", "HEAD")


def verify_checkpoint(tree, plan, head):
    actual = inventory(tree, head)
    expected = inventory(tree, plan["base"])
    source = inventory(tree, plan["checkpoint"])
    expected.update({p: source[p] for p in plan["files"]})
    if actual != expected or specs.dirty(tree):
        raise ValueError(f"체크포인트 파일을 확인하세요 — {tree}")


def discard_checkpoint(root, tree, plan, head, branched):
    # A failed checkout or commit can leave staged checkpoint blobs. Never discard other edits.
    args = ["worktree", "remove"]
    if (git(tree, "rev-parse", "HEAD") != head
            or git(tree, "branch", "--show-current") != (BRANCH if branched else "")
            or git(tree, "ls-files", "--others", "-z") or git(tree, "diff", "--name-only", "-z")):
        raise ValueError(f"복구 작업트리가 변경됐습니다 — {tree}")
    diff = ["diff", "--cached", "--no-renames", "--name-only", "-z"]
    staged = set(git(tree, *diff, "HEAD").split("\0")) - {""}
    if staged:
        if (head != plan["base"] or staged - set(plan["files"])
                or staged.intersection(git(tree, *diff, plan["checkpoint"]).split("\0"))):
            raise ValueError(f"복구용 파일과 다른 변경이 있습니다 — {tree}")
        args.append("--force")
    git(root, *args, str(tree))
    if branched:
        git(root, "update-ref", "-d", f"refs/heads/{BRANCH}", head)


def migrate(spec, root, plan):
    tree = worktree_home(root) / BRANCH
    head, branched = plan["base"], False
    git(root, "worktree", "add", "--detach", str(tree), head)
    try:
        head = checkpoint_core(tree, plan)
        verify_checkpoint(tree, plan, head)
        git(tree, "switch", "-c", BRANCH)
        branched = True
        return save_checkpoint(spec, plan, tree, head)
    except Exception:
        # The atomic spec write can succeed before its notification fails.
        try:
            if branched and oneshot_spec.raw(spec["repo"])["oneshot"].get("rescue"):
                specs.save(spec)
        finally:
            if not branched or oneshot_spec.raw(spec["repo"]) == spec:
                discard_checkpoint(root, tree, plan, head, branched)
        raise


def save_checkpoint(spec, plan, tree, head):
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
    rescue = {"at": time.time(), "from_head": plan["checkpoint"], "from_tests_head": o["tests_head"],
              "design_head": o["design_head"], "core": first["id"], "follow_ups": [s["id"] for s in slices[1:]],
              "monolith": {"branch": oneshot.BRANCH, "head": plan["head"], "pr1": o.get("pr1")},
              "preserved": {k: len(source.get(k) or []) for source, k in
                            [(o, "reviews"), (o, "measures"), (spec, "escalations")]}}
    return oneshot_spec.saved(spec["repo"], oneshot={"stage": "build", "stopped": None, "pr1": None,
                              "active_slice": first["id"], "slices": slices, "rescue": rescue})


@router.get("/api/oneshot/spec/{repo}/rescue")
def inspect(repo: str, options: Options = Query()):
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        return preview(spec, Path(specs.channels.repo_for(repo)), options)


@router.post("/api/oneshot/spec/{repo}/rescue")
def apply(repo: str, body: Apply):
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        root = Path(specs.channels.repo_for(repo))
        plan = preview(spec, root, body)
        if plan["blockers"]:
            raise HTTPException(409, plan["blockers"])
        if body.digest != plan["digest"]:
            raise HTTPException(409, "실행 기록이나 체크포인트가 바뀌었습니다. 다시 확인하세요.")
        release = hold(work._busy, work_lock, spec["worktree"], "작업트리가 사용 중입니다", kind="turn")
        try:
            tree = Path(spec["worktree"])
            if (specs.dirty(tree) or oneshot_spec.raw(repo) != spec or git(tree, "rev-parse", "HEAD") != plan["head"]
                    or git(root, "rev-parse", "refs/heads/main") != plan["base"]):
                raise HTTPException(409, "실행 기록이나 작업트리가 바뀌었습니다.")
            migrate(spec, root, plan)
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
            raise HTTPException(409, str(exc)) from exc
        finally:
            release()
    with oneshot_slice.at("S1"):
        try:
            oneshot_publish.published(repo)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            oneshot_spec.store(repo).stop("block", str(exc))
        else:
            oneshot_build.resume(repo)
    return oneshot_spec.view(oneshot_spec.raw(repo))
