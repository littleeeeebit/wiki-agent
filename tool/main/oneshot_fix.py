"""Step 26 targeted fixes. Ownership comes from merged commits, never the builder's edited plan."""

import json
import os
import re
import time
from pathlib import Path, PurePosixPath

from common import indexes, worktree_home

from . import oneshot_slice


class MergeConflictError(ValueError):
    """`main` conflicted with the paused slice during fix integration."""

    def __init__(self, branch: str, paths: list[str], main: str, landed: str, fallback: str = "") -> None:
        self.branch = branch
        self.paths = [p for p in paths if p]
        self.main = main
        self.landed = landed
        detail = ", ".join(self.paths) or fallback.strip()
        super().__init__(f"{branch} 에 main 을 병합한 뒤 재개하세요 — 충돌: {detail}")


def format_git_error(cmd, path, result) -> str:
    """Full git invocation diagnostics (args, cwd, exit code, stderr/stdout) so failures that
    exit non-zero with empty stderr are never opaque."""
    cmd_str = " ".join(str(a) for a in cmd)
    stderr = (getattr(result, "stderr", "") or "").strip()
    stdout = (getattr(result, "stdout", "") or "").strip()
    out = f"stderr={stderr}" if stderr else (f"stdout={stdout}" if stdout else "stderr=(empty)")
    return f"{cmd_str} (cwd={path}, exit={result.returncode}) — {out}"


def git(sh, path, *args):
    cmd = ["git", *args]
    result = sh(cmd, path, 120)
    if result.returncode:
        raise ValueError(format_git_error(cmd, path, result))
    return result.stdout.rstrip("\r\n")


def patterns(sh, tree, row):
    commit = row["merge"]["commit"]
    stages = set(row.get("verify", {}).get("smoke", []))
    if not stages:
        return []
    plan = json.loads(git(sh, tree, "show", f"{commit}:.wiki/measure.json"))
    return [pattern for stage in plan["smoke"]["stages"] if stage["id"] in stages for pattern in stage["owns"]]


def _add_fix_owners(sh, tree, spec, owners):
    for fix in (spec.get("oneshot") or {}).get("fixes") or []:
        commit = isinstance(fix, dict) and fix.get("status") == "merged" and (fix.get("merge") or {}).get("commit")
        target = commit and fix.get("slice")
        if not target:
            continue
        diff = sh(["git", "diff", "--name-only", "--diff-filter=AM", "--no-renames", "-z", commit + "^", commit],
                  tree, 120)
        if diff.returncode:
            continue
        for name in diff.stdout.split("\0"):
            if name and not name.startswith(("docs/", ".wiki/", ".github/")):
                owners.setdefault(name, set()).add(target)


def _module_tokens(design: dict, slice_row: dict) -> list[list[str]]:
    def words(text: str) -> list[str]:
        parts = re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?=[A-Z][a-z]|$)", text)
        return [p.casefold() for p in parts if p]

    by_id = {it["id"]: it for sec in ("modules", "api") for it in design.get(sec) or []
             if isinstance(it, dict) and it.get("id")}
    labels = [*(slice_row.get("modules") or []), *str(slice_row.get("title") or "").split(" · ")]
    for mid in slice_row.get("modules") or []:
        if item := by_id.get(mid):
            labels.append(str(item.get("name") or item.get("does") or ""))
    return [tok for label in labels if (tok := words(str(label)))]


def _matches_tokens(path: str, token_lists: list[list[str]]) -> bool:
    stem = PurePosixPath(path).stem
    tokens = [p.casefold() for p in re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?=[A-Z][a-z]|$)", stem) if p]
    for label in token_lists:
        if any(tokens[i:i + len(label)] == label for i in range(len(tokens) - len(label) + 1)):
            return True
    return False


def _unscoped_rescued_core(spec: dict, s: dict, globs: list[str]) -> bool:
    rescue = (spec.get("oneshot") or {}).get("rescue") or {}
    return bool(rescue) and s.get("id") == rescue.get("core") and not globs


def _core_file_matches(name: str, own_tokens: list[list[str]], other_tokens: list[list[str]]) -> bool:
    return _matches_tokens(name, own_tokens) and not _matches_tokens(name, other_tokens)


def _owned_commit_names(sh, tree, spec, s, commit, globs) -> list[str]:
    names = (git(sh, tree, "ls-tree", "-rz", "--name-only", commit) if globs else
             git(sh, tree, "diff", "--name-only", "--diff-filter=AM", "--no-renames", "-z", commit + "^", commit))
    raw = [n for n in names.split("\0") if n and not n.startswith(("docs/", ".wiki/", ".github/"))]
    if globs:
        return [n for n in raw if any(PurePosixPath(n).full_match(p) for p in globs)]
    if not _unscoped_rescued_core(spec, s, globs):
        return raw
    o = spec.get("oneshot") or {}
    design = o.get("design") or {}
    own = _module_tokens(design, s)
    others = [t for row in o.get("slices") or [] if row.get("id") != s["id"] for t in _module_tokens(design, row)]
    return [n for n in raw if _core_file_matches(n, own, others)]


def ownership(sh, tree, spec):
    """Index exact contract files and committed module sources, excluding shared project metadata."""
    owners = {}
    for s in oneshot_slice.merged(spec):
        commit = s["merge"]["commit"]
        globs = patterns(sh, tree, s)
        for name in _owned_commit_names(sh, tree, spec, s, commit, globs):
            owners.setdefault(name, set()).add(s["id"])
        for name in s.get("contract") or []:
            owners.setdefault(name, set()).add(s["id"])
    _add_fix_owners(sh, tree, spec, owners)
    return owners


def _case_files(s: dict) -> set[str]:
    return {str(c[2]) for c in s.get("cases") or [] if isinstance(c, list) and len(c) >= 3 and c[2]}


def _shared_runner_files(s: dict) -> set[str]:
    """Runner/config files declared on a merged slice that later slices share when wiring new tests."""
    out = {str(n) for n in s.get("runner_config") or [] if n}
    runner = str(s.get("runner") or "")
    mapped = _case_files(s)
    for name in s.get("contract") or []:
        if name and ((runner and name in runner) or (name not in mapped and oneshot_slice.is_build_config(name))):
            out.add(name)
    return out


def contract_owners(spec, *, shared=()):
    """Merged slices' exclusive contract files, excluding shared runner/config files also pinned by the active slice."""
    active = oneshot_slice.current(spec)
    excluded = {str(n) for n in active.get("contract") or [] if n} | {str(n) for n in shared if n}
    for s in oneshot_slice.merged(spec):
        excluded |= _shared_runner_files(s)
    owners = {}
    for s in oneshot_slice.merged(spec):
        for name in s.get("contract") or []:
            if name and name not in excluded:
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


def _drop_locally_touched(hits, owners, local, changed_slices):
    locally_touched = {sid for name in local for sid in owners.get(name, ())}
    for sid in list(hits):
        if sid in locally_touched and sid not in changed_slices:
            del hits[sid]


def _text_mentions(text, name):
    return name in text and bool(re.search(r"(?<![\w./-])" + re.escape(name) + r"(?![\w/-])", text))


def implicated(spec, owners, text, changed, *, local_edits=()):
    """Exact references only. A requirement also served by this slice is not an upstream diagnosis.
    Files modified by the active slice itself (`local_edits`) cannot implicate an already-merged slice."""
    active = oneshot_slice.current(spec)
    active_contracts = set(active.get("contract") or [])
    local = set(local_edits or ()) - active_contracts
    ids = set(re.findall(r"(?<![a-zA-Z0-9_])[RMP][1-9]\d*(?![a-zA-Z0-9_])", text))
    ids -= set(active.get("requirements") or []) | set(active.get("modules") or [])
    hits = {s["id"]: sorted(matched) for s in oneshot_slice.merged(spec)
            if (matched := ids.intersection(s["requirements"] + s["modules"]))}
    text = text.replace("\\", "/")
    changed_slices = set()
    for name, slices in owners.items():
        if name in active_contracts:
            continue
        if name in changed:
            for sid in slices:
                hits.setdefault(sid, []).append(name)
                changed_slices.add(sid)
        elif name not in local and _text_mentions(text, name):
            for sid in slices:
                hits.setdefault(sid, []).append(name)
    _drop_locally_touched(hits, owners, local, changed_slices)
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


def merge_head(sh, path):
    found = sh(["git", "rev-parse", "--verify", "-q", "MERGE_HEAD"], path, 30)
    return found.stdout.strip() if not found.returncode else ""


def _dirty_lines(sh, path):
    raw = git(sh, path, "status", "--porcelain", "--untracked-files=all")
    return [line for line in raw.splitlines()
            if line and not (indexes.hook_row(path, line)
                             or (line.startswith("?? ")
                                 and line[3:].strip('"').startswith((".wiki/decisions/", ".wiki/memory/"))))]


def _restore_hook_indexes(sh, path):
    for name in indexes.HOOK_FILES:
        if indexes.hook_file(path, name):
            sh(["git", "checkout", "--", name], path, 60)


def checkout(sh, repo_path, s, *, allow_merge_head=None):
    path = Path(s["worktree"])
    if Path(git(sh, path, "rev-parse", "--show-toplevel")).resolve() != path.resolve() or (
            Path(git(sh, path, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
            != Path(git(sh, repo_path, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()):
        raise ValueError(f"조각 작업트리를 확인하세요 — {path}")
    if git(sh, path, "branch", "--show-current") != s["branch"]:
        raise ValueError(f"조각 브랜치가 다릅니다 — {s['branch']} · {path}")
    mh = merge_head(sh, path)
    if allow_merge_head is None:
        if mh:
            raise ValueError(f"진행 중인 병합을 먼저 마무리하세요 — {path} (MERGE_HEAD {mh[:12]})")
        if dirty := _dirty_lines(sh, path):
            raise ValueError(f"커밋하지 않은 변경을 확인하세요 — {path}\n" + "\n".join(dirty))
    elif mh and mh != allow_merge_head:
        raise ValueError(f"진행 중인 병합 대상이 현재 main 과 다릅니다 — {mh[:12]} ≠ {allow_merge_head[:12]}")
    return git(sh, path, "rev-parse", "HEAD")


def prepare_conflict_merge(sh, repo_path, paused, fix):
    """Start the exact `--no-commit --no-ff` merge on the host so any agent (including Gemini) can resolve conflicts."""
    path = Path(paused["worktree"])
    before = paused["head"]
    main = git(sh, repo_path, "rev-parse", "refs/heads/main")
    landed = fix["merge"]["commit"]
    cmd = ["git", "merge-base", "--is-ancestor", landed, main]
    check = sh(cmd, path)
    if check.returncode:
        raise ValueError(f"수정 커밋 {landed} 이 main {main} 에 없습니다. main 동기화 후 재개하세요. — "
                         + format_git_error(cmd, path, check))
    mh = merge_head(sh, path)
    if mh:
        now = checkout(sh, repo_path, paused, allow_merge_head=main)
        if now != before:
            raise ValueError(f"병합 중인 HEAD 가 일시정지 커밋과 다릅니다 — {now[:12]} ≠ {before[:12]}")
    else:
        now = checkout(sh, repo_path, paused)
        if now != before:
            raise ValueError(f"조각 HEAD 가 일시정지 커밋과 다릅니다 — {now[:12]} ≠ {before[:12]}")
        _restore_hook_indexes(sh, path)
        result = sh(["git", "-c", f"core.hooksPath={os.devnull}", "-c", "rerere.enabled=false", "merge",
                     "--no-commit", "--no-ff", "--no-autostash", "--no-overwrite-ignore", main], path, 120)
        if result.returncode not in (0, 1) or merge_head(sh, path) != main:
            raise ValueError(f"{paused['branch']} 에 main 병합을 시작하지 못했습니다 — "
                             + (result.stderr or result.stdout or "git merge").strip())
    unmerged = sh(["git", "-c", "core.quotepath=off", "diff", "--name-only", "--diff-filter=U"], path, 30)
    paths = [line.strip() for line in unmerged.stdout.splitlines() if line.strip()]
    return main, landed, paths


def integrate(sh, repo_path, paused, fix):
    """Preflight in the object database. Recognize a completed merge if the server died before saving it."""
    path = Path(paused["worktree"])
    before = paused["head"]
    now = checkout(sh, repo_path, paused)
    main = git(sh, repo_path, "rev-parse", "refs/heads/main")
    landed = fix["merge"]["commit"]
    cmd = ["git", "merge-base", "--is-ancestor", landed, main]
    check = sh(cmd, path)
    if check.returncode:
        raise ValueError(f"수정 커밋 {landed} 이 main {main} 에 없습니다. main 동기화 후 재개하세요. — "
                         + format_git_error(cmd, path, check))
    if now == before:
        preview = sh(["git", "merge-tree", "--write-tree", "--name-only", "-z", now, main], path, 120)
        if preview.returncode:
            paths = [p for p in preview.stdout.split("\0\0")[0].split("\0")[1:] if p]
            raise MergeConflictError(paused["branch"], paths, main, landed, preview.stderr)
        _restore_hook_indexes(sh, path)
        git(sh, path, "merge", "--no-ff", "--no-edit", main)
        now = checkout(sh, repo_path, paused)
    for parent in (before, main):
        p_cmd = ["git", "merge-base", "--is-ancestor", parent, now]
        p_check = sh(p_cmd, path)
        if p_check.returncode:
            raise ValueError(f"병합 부모를 확인하세요 — {before} + {main} · HEAD {now} — "
                             + format_git_error(p_cmd, path, p_check))
    git(sh, path, "merge-base", "--is-ancestor", landed, now)
    if paused.get("tests_head"):
        git(sh, path, "merge-base", "--is-ancestor", paused["tests_head"], now)
    stage = "build" if paused.get("tests_head") else "tests"
    return {"stage": stage, "head": now, "base": main, "slice_base": main, "paused": None, "fix_merge": None,
            "working": stage, "stopped": None, "review": None, "smoke": None, "regression": None,
            "fix": None, "episode_from": None, "gate": (paused.get("gate") or {}).get("command", "")}
