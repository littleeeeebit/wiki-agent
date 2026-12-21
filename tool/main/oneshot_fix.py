"""Step 26 targeted fixes. Ownership comes from merged commits, never the builder's edited plan."""

import json
import re
import time
from pathlib import Path, PurePosixPath

from common import worktree_home

from . import oneshot_slice


def git(sh, path, *args):
    result = sh(["git", *args], path, 120)
    if result.returncode:
        raise ValueError((result.stderr or result.stdout or "git " + args[0]).strip())
    return result.stdout.rstrip("\r\n")


def patterns(sh, tree, row):
    commit = row["merge"]["commit"]
    stages = set(row.get("verify", {}).get("smoke", []))
    if not stages:
        return []
    plan = json.loads(git(sh, tree, "show", f"{commit}:.wiki/measure.json"))
    return [pattern for stage in plan["smoke"]["stages"] if stage["id"] in stages for pattern in stage["owns"]]


def ownership(sh, tree, spec):
    """Index exact contract files and committed module sources, excluding shared project metadata."""
    owners = {}
    for s in oneshot_slice.merged(spec):
        commit = s["merge"]["commit"]
        globs = patterns(sh, tree, s)
        names = (git(sh, tree, "ls-tree", "-rz", "--name-only", commit) if globs else
                 git(sh, tree, "diff", "--name-only", "--diff-filter=AM", "--no-renames", "-z", commit + "^", commit))
        for name in names.split("\0"):
            if not name or name.startswith(("docs/", ".wiki/", ".github/")):
                continue
            if not globs or any(PurePosixPath(name).full_match(p) for p in globs):
                owners.setdefault(name, set()).add(s["id"])
        for name in s.get("contract") or []:
            owners.setdefault(name, set()).add(s["id"])
    return owners


def failures(text):
    """Keep diagnoses and failed case lines, excluding passing tests and dependency descriptions."""
    signal = re.compile(r"\b(?:fail(?:s|ed|ing|ures?)?|errors?|broken|defects?|regressed|bug|crash(?:ed|es)?)\b"
                        r"|실패|오류|결함|깨졌", re.I)
    green = re.compile(r"\b(?:pass(?:ed|ing|es)?|skipped|ok|(?:no|zero|0)\s+(?:fail\w*|errors?|defects?))\b"
                       r"|통과|성공", re.I)
    return "\n".join(part for part in re.split(r"[\n;,]|[.!?]\s+", text)
                     if signal.search(part) and not green.search(part))


def implicated(spec, owners, text, changed):
    """Exact references only. A requirement also served by this slice is not an upstream diagnosis."""
    active = oneshot_slice.current(spec)
    ids = set(re.findall(r"(?<![a-zA-Z0-9_])[RMP][1-9]\d*(?![a-zA-Z0-9_])", text))
    ids -= set(active.get("requirements") or [])
    hits = {}
    for s in oneshot_slice.merged(spec):
        if matched := ids.intersection(s["requirements"] + s["modules"]):
            hits[s["id"]] = sorted(matched)
    text = text.replace("\\", "/")
    for name, slices in owners.items():
        if name in changed or (name in text and re.search(r"(?<![\w./-])" + re.escape(name) + r"(?![\w/-])", text)):
            for sid in slices:
                hits.setdefault(sid, []).append(name)
    if len(hits) > 1:
        raise ValueError(f"수정할 조각 하나와 해당 경로를 지정하세요 — {hits}")
    return hits


def record(spec, repo_path, main, target, source, evidence, locations, paused_head):
    o = spec["oneshot"]
    paused = oneshot_slice.current(spec)
    n = len(o.get("fixes") or []) + 1
    branch = f"oneshot-fix-{target['id'].lower()}-{n}"
    fix = oneshot_slice.plan([target], spec)[0]
    fix.update(id=f"F{n}", slice=target["id"], resume_slice=paused["id"], walking_skeleton=False,
               title=f"{target['id']} 수정 · {target['title']}", branch=branch,
               worktree=str(worktree_home(repo_path) / branch), base=main, slice_base=main,
               tests_head=main, stage="build", working="cut", status="active",
               implicated_by={"worker": source, "locations": locations, "text": evidence},
               gate={"command": target["gate"]["command"], "passed": False})
    for key in ("contract", "cases", "runner", "runner_root", "tests"):
        if key in target:
            fix[key] = target[key]
    fields = {"paused": fix["id"], "head": paused_head, "working": None, "review": None,
              "active_slice": fix["id"], "fixes": [*(o.get("fixes") or []), fix]}
    if source == "owner":
        said = {"text": evidence, "ts": time.time(), "stage": paused["stage"], "into_turn": False,
                "defect": True, "slice": fix["id"]}
        fields["told"] = [*(o.get("told") or []), said]
    return fields


def related_addition(name, target, owned, globs):
    """A new test must name the slice, a module or one of its files. Without globs use source siblings."""
    file = PurePosixPath(name)
    sources = [p for p in owned if p.as_posix() not in target["contract"]]
    if any(file.full_match(p) for p in globs):
        return True
    if re.search(r"(^|[./_-])(?:tests?|spec)(?=[./_-]|$)", name, re.I):
        labels = [target["id"], *target["modules"], *(p.stem for p in owned)]
        return any(re.search(r"(?<![a-z0-9])" + re.escape(label) + r"(?![a-z0-9])", file.stem, re.I)
                   for label in labels)
    return not globs and any(file.parent == p.parent and file.suffix == p.suffix
                             and file.stem.startswith((p.stem + "_", p.stem + "-")) for p in sources)


def scope(sh, path, spec, changed):
    fix = oneshot_slice.current(spec)
    owners = ownership(sh, path, spec)
    target = oneshot_slice.find(spec, fix["slice"])
    globs = patterns(sh, path, target)
    owned = {PurePosixPath(name) for name, ids in owners.items() if ids == {target["id"]}}
    existing = set(git(sh, path, "ls-tree", "-rz", "--name-only", fix["slice_base"]).split("\0"))
    return sorted(name for name in changed if PurePosixPath(name) not in owned
                  and (name in existing or name in owners or name.startswith((".wiki/", "docs/", ".github/"))
                       or not related_addition(name, target, owned, globs)))


def checkout(sh, repo_path, s):
    path = Path(s["worktree"])
    if Path(git(sh, path, "rev-parse", "--show-toplevel")).resolve() != path.resolve() or (
            Path(git(sh, path, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
            != Path(git(sh, repo_path, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()):
        raise ValueError(f"조각 작업트리를 확인하세요 — {path}")
    if git(sh, path, "branch", "--show-current") != s["branch"]:
        raise ValueError(f"조각 브랜치가 다릅니다 — {s['branch']} · {path}")
    if dirty := git(sh, path, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError(f"커밋하지 않은 변경을 확인하세요 — {path}\n{dirty}")
    return git(sh, path, "rev-parse", "HEAD")


def integrate(sh, repo_path, paused, fix):
    """Preflight in the object database. Recognize a completed merge if the server died before saving it."""
    path = Path(paused["worktree"])
    before = paused["head"]
    now = checkout(sh, repo_path, paused)
    main = git(sh, repo_path, "rev-parse", "refs/heads/main")
    landed = fix["merge"]["commit"]
    if sh(["git", "merge-base", "--is-ancestor", landed, main], path).returncode:
        raise ValueError(f"수정 커밋 {landed} 이 main {main} 에 없습니다. main 동기화 후 재개하세요.")
    if now == before:
        preview = sh(["git", "merge-tree", "--write-tree", "--name-only", "-z", now, main], path, 120)
        if preview.returncode:
            paths = preview.stdout.split("\0\0")[0].split("\0")[1:]
            raise ValueError(f"{paused['branch']} 에 main 을 병합한 뒤 재개하세요 — 충돌: "
                             + (", ".join(paths) or preview.stderr))
        git(sh, path, "merge", "--no-ff", "--no-edit", main)
        now = checkout(sh, repo_path, paused)
    parents = git(sh, path, "show", "-s", "--format=%P", now).split()
    if parents != [before, main]:
        raise ValueError(f"병합 부모를 확인하세요 — {before} + {main} · HEAD {now}")
    git(sh, path, "merge-base", "--is-ancestor", landed, now)
    if paused.get("tests_head"):
        git(sh, path, "merge-base", "--is-ancestor", paused["tests_head"], now)
    stage = "build" if paused.get("tests_head") else "tests"
    return {"stage": stage, "head": now, "base": main, "slice_base": main, "paused": None,
            "working": stage, "stopped": None, "review": None, "smoke": None, "regression": None,
            "fix": None, "episode_from": None, "gate": (paused.get("gate") or {}).get("command", "")}
