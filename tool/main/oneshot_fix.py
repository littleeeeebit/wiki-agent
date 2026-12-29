"""Step 26 targeted fixes. Ownership comes from merged commits, never the builder's edited plan."""

import json
import os
import re
import time
from pathlib import Path, PurePosixPath

from common import indexes, worktree_home

from . import oneshot_exclusions as exclusions, oneshot_measure_scope, oneshot_slice
from .oneshot_measurement_evidence import is_no_change_merge
from .oneshot_refusal import blocking_indices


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


def _word_tokens(text: str) -> list[str]:
    parts = re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?=[A-Z][a-z]|$)", text)
    return [p.casefold() for p in parts if p]


def _has_seq(tokens: list[str], seq: list[str]) -> bool:
    return bool(seq) and any(tokens[i:i + len(seq)] == seq for i in range(len(tokens) - len(seq) + 1))


_TEST_WORDS = frozenset({"test", "tests", "spec", "specs"})


def _is_test_path(name: str) -> bool:
    file = PurePosixPath(name)
    if any(tok in _TEST_WORDS for seg in file.parts[:-1] for tok in _word_tokens(seg)):
        return True
    stem_tokens = _word_tokens(file.stem)
    return bool(stem_tokens) and (stem_tokens[0] in _TEST_WORDS or stem_tokens[-1] in _TEST_WORDS)


def _diff_name_status(sh, tree, commit: str) -> list[tuple[str, str]]:
    diff = sh(["git", "diff", "--name-status", "--diff-filter=AM", "--no-renames", "-z", commit + "^", commit],
              tree, 120)
    if diff.returncode:
        return []
    parts = diff.stdout.split("\0")
    out = []
    i = 0
    while i + 1 < len(parts):
        status, name = parts[i], parts[i + 1]
        i += 2
        if status and name and not name.startswith(("docs/", ".wiki/", ".github/")):
            out.append((status[0], name))
    return out


def _fix_file_allowed_for_owner(status: str, name: str, target: str, owners: dict, own, others, rescued_core: bool) -> bool:
    existing = owners.get(name) or set()
    if existing - {target}:
        return False
    if status == "A":
        stem_tokens = _word_tokens(PurePosixPath(name).stem)
        if _matches_tokens(name, others) and not _matches_tokens(name, own) and not _has_seq(stem_tokens, _word_tokens(target)):
            return False
        return True
    if rescued_core:
        return _core_file_matches(name, own, others)
    return not (_matches_tokens(name, others) and target not in existing)


def _add_fix_owners(sh, tree, spec, owners):
    o = spec.get("oneshot") or {}
    design = o.get("design") or {}
    for fix in o.get("fixes") or []:
        commit = isinstance(fix, dict) and fix.get("status") == "merged" and (fix.get("merge") or {}).get("commit")
        target = commit and fix.get("slice")
        if not target or is_no_change_merge(fix):
            continue
        target_row = oneshot_slice.find(spec, target)
        own = _module_tokens(design, target_row)
        others = [t for row in o.get("slices") or [] if row.get("id") != target for t in _module_tokens(design, row)]
        rescued_core = _unscoped_rescued_core(spec, target_row, patterns(sh, tree, target_row) if target_row else [])
        for status, name in _diff_name_status(sh, tree, commit):
            if _fix_file_allowed_for_owner(status, name, target, owners, own, others, rescued_core):
                owners.setdefault(name, set()).add(target)


def _module_tokens(design: dict, slice_row: dict) -> list[list[str]]:
    by_id = {it["id"]: it for sec in ("modules", "api") for it in design.get(sec) or []
             if isinstance(it, dict) and it.get("id")}
    labels = [*(slice_row.get("modules") or []), *str(slice_row.get("title") or "").split(" · ")]
    for mid in slice_row.get("modules") or []:
        if item := by_id.get(mid):
            labels.append(str(item.get("name") or item.get("does") or ""))
    return [tok for label in labels if (tok := _word_tokens(str(label)))]


def _matches_tokens(path: str, token_lists: list[list[str]]) -> bool:
    tokens = _word_tokens(PurePosixPath(path).stem)
    return any(_has_seq(tokens, label) for label in token_lists)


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
    runner = " ".join(s.get(k) or "" for k in ("runner", "review_runner", "after_measure_runner", "case_runner"))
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


_TRANSPORT = re.compile(r"\b(?:HTTP\s*0|connection (?:refused|reset)|ECONNREFUSED|timed out|"
                        r"unreachable(?!\s+(?:code|statement|branch|pattern|arm|expression))|"
                        r"failed to connect|dns error|WebException)\b", re.I)


def failures(text):
    """Keep diagnoses and failed case lines, excluding passing tests and dependency descriptions."""
    signal = re.compile(r"\b(?:fail(?:s|ed|ing|ures?)?|errors?|broken|defects?|regressed|bug|crash(?:ed|es)?)\b"
                        r"|실패|오류|결함|깨졌", re.I)
    green = re.compile(r"\b(?:pass(?:ed|ing|es)?|skipped|ok|(?:no|zero|0)\s+(?:fail\w*|errors?|defects?))\b"
                       r"|통과|성공", re.I)
    kept = []
    for line in text.splitlines():
        clauses = [part.strip() for part in re.split(r"[;,]|[.!?]\s+", line) if not green.search(part)]
        if any(signal.search(part) for part in clauses):
            kept.append("; ".join(part for part in clauses if signal.search(part) or _TRANSPORT.search(part)))
    return "\n".join(kept)


def _drop_locally_touched(hits, owners, local, changed_slices):
    locally_touched = {sid for name in local for sid in owners.get(name, ())}
    for sid in list(hits):
        if sid in locally_touched and sid not in changed_slices:
            del hits[sid]


def _text_mentions(text, name):
    return name in text and bool(re.search(r"(?<![\w./-])" + re.escape(name) + r"(?![\w/-])", text))


def _diagnosis_ids(text):
    return {key for line in text.splitlines() if not _TRANSPORT.search(line)
            for key in re.findall(r"(?<![a-zA-Z0-9_])[RMP][1-9]\d*(?![a-zA-Z0-9_])", line)}


def implicated(spec, owners, text, changed, *, local_edits=()):
    """Exact references only. A requirement also served by this slice is not an upstream diagnosis.
    Files modified by the active slice itself (`local_edits`) cannot implicate an already-merged slice."""
    active = oneshot_slice.current(spec)
    active_contracts = set(active.get("contract") or [])
    local = set(local_edits or ()) - active_contracts
    ids = _diagnosis_ids(text)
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


def _measure_metric_hit(spec: dict, metric: dict, active: dict, merged: list[dict], active_reqs: set[str]):
    owners = oneshot_measure_scope.metric_owner_slices(spec, metric)
    mreqs = {str(r) for r in metric.get("requirements") or [] if r}
    if active["id"] in owners or (mreqs & active_reqs):
        return None, True
    merged_ids = {s["id"] for s in merged}
    call_owners = oneshot_measure_scope.metric_owner_slices(spec, metric, calls_only=True)
    if call_owners:
        matched = call_owners & merged_ids
        if not matched:
            return {}, False
        design = (spec.get("oneshot") or {}).get("design") or {}
        mids = set(oneshot_measure_scope.modules_for_calls(design, metric.get("calls") or []))
        hits = {}
        for s in merged:
            if s["id"] in matched:
                hits[s["id"]] = sorted({*(metric.get("calls") or []), *(mids & set(s.get("modules") or []))})
        return hits, False
    hits = {s["id"]: sorted(found) for s in merged if (found := (mreqs - active_reqs) & set(s.get("requirements") or []))}
    return hits, False


def implicated_measure(spec: dict, failed_metrics_list: list[dict]) -> dict[str, list[str]]:
    """Attribute failed measurement metrics: active-slice-first, calls-first, no crash on multi-slice ties."""
    active = oneshot_slice.current(spec)
    if not active or active.get("resume_slice"):
        return {}
    merged = oneshot_slice.merged(spec)
    if not merged:
        return {}
    active_reqs = set(active.get("requirements") or []) | set((active.get("verify") or {}).get("measure") or [])
    judged = [
        m for m in failed_metrics_list or ()
        if isinstance(m, dict) and not m.get("informational")
        and oneshot_measure_scope.metric_in_slice_scope(spec, m)
    ]
    hits: dict[str, set[str]] = {}
    for metric in judged:
        found, local = _measure_metric_hit(spec, metric, active, merged, active_reqs)
        if local:
            return {}
        for sid, locs in (found or {}).items():
            hits.setdefault(sid, set()).update(locs)
    return {sid: sorted(locs) for sid, locs in hits.items()} if len(hits) == 1 else {}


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
               gate={"command": oneshot_slice.gate_command(target["gate"]), "passed": False})
    for key in ("contract", "cases", "runner", "review_cases", "runner_config", "runner_root",
                "after_measure_runner", "case_runner", "tests"):
        if key in target:
            fix[key] = target[key]
    # The target owns its cases. Its old selector can predate regressions already on main.
    suite = oneshot_slice.merged_runner(spec)
    if suite and (suite["review_runner"] or suite["after_measure_runner"]):
        gate = suite.pop("gate")
        fix.update(suite, gate={"command": gate, "passed": False})
        fix["contract"] = list(dict.fromkeys([*fix["contract"], *suite["runner_config"]]))
    fields = {"paused": fix["id"], "head": paused_head, "working": None, "review": None,
              "active_slice": fix["id"], "fixes": [*(o.get("fixes") or []), fix]}
    if source == "owner":
        said = {"text": evidence, "ts": time.time(), "stage": paused["stage"], "into_turn": False,
                "defect": True, "slice": fix["id"]}
        fields["told"] = [*(o.get("told") or []), said]
    return fields


def _load_plan_for_fix(sh, path, target: dict, fix: dict) -> dict | None:
    revs = [r for r in ((target.get("merge") or {}).get("commit"), fix.get("slice_base")) if r]
    for rev in revs:
        try:
            raw = git(sh, path, "show", f"{rev}:.wiki/measure.json")
            data = json.loads(raw)
            if isinstance(data, dict):
                return data
        except (ValueError, OSError):
            continue
    return None


def _matches_any_label(file: PurePosixPath, labels: list[str], other_slices) -> bool:
    stem_tokens = _word_tokens(file.stem)
    if any(_has_seq(stem_tokens, _word_tokens(str(sid))) for sid in other_slices):
        return False
    return any(_has_seq(stem_tokens, tok) for label in labels if (tok := _word_tokens(str(label))))


def related_addition(name, target, owned, globs, *, extra_labels=(), other_slices=()):
    """A new test must name the slice, a module or one of its files. Without globs use source siblings."""
    file = PurePosixPath(name)
    sources = [p for p in owned if p.as_posix() not in target["contract"]]
    if any(file.full_match(p) for p in globs):
        return True
    if _is_test_path(name):
        labels = [target["id"], *target["modules"], *(p.stem for p in owned), *extra_labels]
        return _matches_any_label(file, labels, other_slices)
    return not globs and any(file.parent == p.parent and file.suffix == p.suffix
                             and file.stem.startswith((p.stem + "_", p.stem + "-")) for p in sources)


def _fix_scope_context(sh, path, spec: dict, fix: dict, target: dict, existing: set[str],
                       all_contracts: set[str], other_merged_owned: set[str]) -> tuple[bool, list[str], list[str]]:
    ctx = oneshot_measure_scope.fix_measure_context(spec, _load_plan_for_fix(sh, path, target, fix))
    if not ctx["is_measure_fix"]:
        return False, [], []
    chapter_owns = list(ctx["chapter_owns"])
    chapter_stems = [
        PurePosixPath(n).stem for n in existing
        if n not in all_contracts and n not in other_merged_owned
        and not n.startswith((".wiki/", "docs/", ".github/"))
        and any(PurePosixPath(n).full_match(p) for p in chapter_owns)
    ] if chapter_owns else []
    design = (spec.get("oneshot") or {}).get("design") or {}
    mod_names = [
        str(m.get("name") or "") for m in design.get("modules") or []
        if isinstance(m, dict) and str(m.get("id")) in set(ctx["modules"])
    ]
    return True, chapter_owns, [*ctx["modules"], *mod_names, *ctx["chapter_ids"], *chapter_stems]


def _allowed_fix_path(name: str, owned: set[PurePosixPath], all_contracts: set[str], other_merged_owned: set[str],
                      existing: set[str], owners: dict, target: dict, globs: list[str],
                      is_measure_fix: bool, chapter_owns: list[str], extra_labels: list[str],
                      other_slices: set[str]) -> bool:
    file = PurePosixPath(name)
    if file in owned:
        return True
    if name.startswith((".wiki/", "docs/", ".github/")) or name in all_contracts or name in other_merged_owned:
        return False
    if chapter_owns and any(file.full_match(p) for p in chapter_owns):
        return True
    if name not in existing and name not in owners:
        return related_addition(name, target, owned, globs, extra_labels=extra_labels, other_slices=other_slices)
    return is_measure_fix and name in existing and _is_test_path(name) and related_addition(
        name, target, owned, [], extra_labels=extra_labels, other_slices=other_slices)


def _outside_unlocked_contracts(fix: dict, changed) -> list[str] | None:
    if fix.get("stage") != "tests" or not fix.get("unlocked_contracts"):
        return None
    unlocked = {PurePosixPath(str(p).replace("\\", "/")).as_posix() for p in fix["unlocked_contracts"]}
    return sorted(name for name in changed if PurePosixPath(str(name).replace("\\", "/")).as_posix() not in unlocked)


def _without_approved_producer(sh, path, fix, changed):
    if approved := fix.get("plan_commit"):
        # Only the producer's exact revision is inherited. Keep the fix's earlier edits in scope.
        rev, name = approved["head"], approved["path"]
        if (sh(["git", "merge-base", "--is-ancestor", rev, "HEAD"], path, 30).returncode
                or sh(["git", "diff", "--quiet", rev, "--", ":(literal)" + name], path, 30).returncode):
            raise ValueError(f"승인한 빌드 커밋과 파일이 다릅니다 — {name}")
        changed = [p for p in changed if p != name]
    return changed


def scope(sh, path, spec, changed):
    fix = oneshot_slice.current(spec)
    if (outside := _outside_unlocked_contracts(fix, changed)) is not None:
        return outside
    changed = _without_approved_producer(sh, path, fix, changed)
    owners = ownership(sh, path, spec)
    target = oneshot_slice.find(spec, fix["slice"])
    globs = patterns(sh, path, target)
    owned = {PurePosixPath(name) for name, ids in owners.items() if ids == {target["id"]}}
    other_merged_owned = {name for name, ids in owners.items() if ids and target["id"] not in ids}
    slices = (spec.get("oneshot") or {}).get("slices") or []
    all_contracts = ({str(p) for row in slices for p in row.get("contract") or []}
                     | {str(p) for p in fix.get("contract") or []})
    other_slices = {row["id"] for row in slices if row.get("id") != target["id"]}
    existing = set(git(sh, path, "ls-tree", "-rz", "--name-only", fix["slice_base"]).split("\0"))
    is_measure, chapter_owns, extra_labels = _fix_scope_context(
        sh, path, spec, fix, target, existing, all_contracts, other_merged_owned)
    return sorted(
        name for name in changed
        if not _allowed_fix_path(name, owned, all_contracts, other_merged_owned, existing, owners,
                                 target, globs, is_measure, chapter_owns, extra_labels, other_slices)
    )


def merge_head(sh, path):
    found = sh(["git", "rev-parse", "--verify", "-q", "MERGE_HEAD"], path, 30)
    return found.stdout.strip() if not found.returncode else ""


def _dirty_lines(sh, path):
    raw = git(sh, path, "-c", "core.quotepath=off", "status", "--porcelain", "--untracked-files=all")
    return [line for line in raw.splitlines() if line and not indexes.ignored_row(path, line)]


def _restore_hook_indexes(sh, path, target=""):
    if target:
        indexes.clear_hook_files(path, target)
        return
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


def _check_producer_file(sh, tree, spec, fix, rev, parent, name):
    # Compare the entire delta, including deletions, renames and file modes.
    delta = git(sh, tree, "diff", "--raw", "--no-renames", "-z", parent, rev).split("\0")
    target = oneshot_slice.find(spec, fix["slice"])
    plan = _load_plan_for_fix(sh, tree, target, fix) or {}
    owns = [p for c in plan.get("chapters", []) if c.get("episode") == fix["episode_from"] for p in c.get("owns", [])]
    if (delta[1:] != [name, ""] or not delta[0].startswith(":100644 100644 ") or not delta[0].endswith(" M")
            or name.startswith((".wiki/", "docs/", ".github/", "scripts/")) or _is_test_path(name)
            or oneshot_slice.is_build_config(name)
            or any(name in (row.get(k) or []) for row in oneshot_slice.lanes(spec["oneshot"]) for k in ("contract", "runner_config"))
            or not any(PurePosixPath(name).full_match(p) for p in owns)
            or sh(["git", "diff", "--quiet", fix["slice_base"], parent, "--", ":(literal)" + name], tree, 30).returncode):
        raise ValueError(f"승인한 에피소드의 기존 소스 파일 하나만 통합할 수 있습니다 — {name}")
    if spec["oneshot"].get("source_exclusions"):
        exclusions.active_design(spec)
        exclusions.check(spec["oneshot"], [name, git(sh, tree, "show", f"{rev}:{name}")], "승인한 빌드 커밋")


def integrate_plan(sh, repo_path, spec, approved):
    """Fast-forward just the approved chapter source. A retry after Git advanced is idempotent."""
    fix = oneshot_slice.current(spec)
    tree = Path(fix["worktree"])
    rev, parent, name = approved["head"], approved["parent"], approved["path"]
    current = checkout(sh, repo_path, fix)
    if current not in (parent, rev) or git(sh, tree, "show", "-s", "--format=%H %P", rev) != f"{rev} {parent}":
        raise ValueError("실측한 HEAD의 직계 자식 커밋 한 개만 통합할 수 있습니다.")
    _check_producer_file(sh, tree, spec, fix, rev, parent, name)
    if current != rev:
        git(sh, tree, "merge", "--ff-only", "--no-autostash", rev)
        if checkout(sh, repo_path, fix) != rev:
            raise ValueError("통합 후 작업트리가 승인한 커밋과 다릅니다.")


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
        _restore_hook_indexes(sh, path, main)
        result = sh(["git", "-c", f"core.hooksPath={os.devnull}", "-c", "rerere.enabled=false", "merge",
                     "--no-commit", "--no-ff", "--no-autostash", "--no-overwrite-ignore", main], path, 120)
        if result.returncode not in (0, 1) or merge_head(sh, path) != main:
            raise ValueError(f"{paused['branch']} 에 main 병합을 시작하지 못했습니다 — "
                             + (result.stderr or result.stdout or "git merge").strip())
    unmerged = sh(["git", "-c", "core.quotepath=off", "diff", "--name-only", "--diff-filter=U"], path, 30)
    paths = [line.strip() for line in unmerged.stdout.splitlines() if line.strip()]
    return main, landed, paths


def _resume_repair(paused, before, now):
    if pending := paused.get("pending_review_findings"):
        return "review", pending
    reason = paused.get("fix")
    if reason == "full_gate":
        return reason, None
    if reason == "review":
        last = next((r for r in reversed(paused.get("reviews") or []) if r.get("verdict") == "refuse"), None)
        if last and before == last.get("head"):
            indices = blocking_indices(paused, last)
            if not indices:
                return None, None
            if now != before:
                return "review", {"head": before, "indices": indices}
            return "review", None
    elif now == before:
        if reason in ("plan", "moved"):
            return reason, None
        latest = (paused.get("measures") or [paused.get("measure") or {}])[-1]
        if reason == "measure" and isinstance(latest, dict) and before == latest.get("head"):
            return reason, None
    return None, None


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
        _restore_hook_indexes(sh, path, main)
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
    keep_fix, pending = _resume_repair(paused, before, now)
    stop = (pending or {}).get("next_stop")
    if stop:
        pending = {k: pending[k] for k in ("head", "indices")} if pending["indices"] else None
        keep_fix = "review" if pending else None
    return {"stage": stage, "head": now, "base": main, "slice_base": main, "paused": None, "fix_merge": None,
            "working": None if stop else stage, "stopped": stop, "review": None, "review_head": None,
            "smoke": None, "regression": None,
            "fix": keep_fix, "pending_review_findings": pending, "episode_from": None,
            "gate": oneshot_slice.gate_command(paused.get("gate"))}
