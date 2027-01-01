"""oneshot S4's backend review: a read-only reading of the build, between agents and before any pull request.

`docs/plans/oneshot/3-spec-backend.md` ("Backend review") is the design.
The input is frozen per HEAD: the design and the requirements go into the turn's prompt, the diff from the
base commit is written where `pr_diff` reads it, and a copy is kept in the run's folder as the record.
A refusal goes to the build and the new HEAD is reviewed again, up to the Review Loop's round cap; the
refusal that reaches it stops the run with `review`. `docs/plans/oneshot/12-review-converges-on-measurement.md`
adds what makes the rounds converge: the builder's answers reach the next review, which accepts or rebuts
them; an area the builder keeps answering, or one refused again after its one replacement, goes to the
owner (`conflict`); a finding whose fix belongs to a kind's later build waits for it (`later`); and the
review reads the real measurement the owner approved. Nothing here pushes.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import requirement_fidelity as fidelity

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from agent import read_tools
from common import masked

from . import oneshot, oneshot_answers, oneshot_build, oneshot_desktop, oneshot_fake, oneshot_fix, oneshot_front, oneshot_harness, oneshot_measure_scope, oneshot_slice, oneshot_spec, runtime, specs, work  # noqa: F401 — `oneshot_front` registers `split`
from . import oneshot_convergence_progress as progress
from . import oneshot_sla_timeout
from .oneshot_profile import environment, kinds_of, shape
from .query import ROOT, _lock as work_lock, hold
from .oneshot_fake import faked_file
from .oneshot_kept import measured_text
from .oneshot_refusal import area_of, blocking_indices, ruled_out, waits
from .oneshot_measurement_evidence import measured, pre_problem, zero_diff_fix_skips_measure
from .oneshot_contract import evidence_return, owing as owing
from .oneshot_merge import needs_full_gate as _needs_full_gate

SEVERITIES = ("P0", "P1", "P2")
DEVICE_KINDS = ("android", "desktop")   # the kinds whose S7 runs the app on a device the host's tests cannot
# Where a kind's deferred check reads its evidence (`docs/plans/oneshot/9-kinds.md`, "Owed checks for
# `desktop`"): a PC app's `look` reads UI Automation in the owned session, its `owner` needs the owner's screen.
SOURCES = {"desktop": ("look", "owner")}
ROUNDS_PROMPT = (ROOT / "tool/prompts/oneshot-review-rounds.md").read_text(encoding="utf-8")
KEEPS = {"review": "리뷰어 쪽", "build": "빌더 쪽", "owner": "주인이 직접 정함"}
MAX_NOTE = 2_000
router = APIRouter()


def cap() -> int:
    """Refusals before the run stops: the Review Loop's round cap, so the review and its repair loop as a PR's do."""

    from . import loop   # it imports `specs`, which imports this module's neighbours

    return loop.settings()["rounds"]


def reviewer() -> dict:
    """The model the Review Loop settings name: an independent reader, not the builder's role."""

    from . import loop   # it imports `specs`, which imports this module's neighbours

    model = loop.review_model()
    return {"model": model, "effort": "" if model.startswith("agy:") else loop.settings()["review_effort"]}


oneshot.ROLES["review"] = reviewer


def begin(repo: str) -> None:
    """After the build passed: one review worker; a start refused by a shutdown leaves it resumable. A run held
    at or before the review by its kind's stop starts none: its stop is put back."""

    if oneshot_build.stopped_for_kind(repo):
        return
    try:
        oneshot.start_worker(oneshot_spec.store(repo), "review", review, (repo,), {})
    except HTTPException:
        oneshot_spec.store(repo).stop("restart", "서버가 꺼지는 중이라 백엔드 리뷰를 시작하지 못했다")


oneshot_spec.ENTRIES["review"] = begin


class MovedError(ValueError):
    """The worktree is no longer the HEAD the build passed."""


def tree_of(spec: dict, passed: str = "built_head") -> Path:
    """The checkout a backend stage reads and holds: the active slice's own worktree when the run has one, else the
    run's own. The screen lane always reads the run's."""

    s = oneshot_slice.current(spec) if passed in ("built_head", "review_head") else {}
    return Path(s.get("worktree") or spec["worktree"])


def passed_of(spec: dict, passed: str) -> str:
    """The field a screen stage's holding reads: `screen_head` on a run whose screen lane stands (a sliced or
    rescued record whose walking skeleton merged), else `built_head`, which is what an unsliced run always read."""

    return passed if passed != "screen_head" or oneshot_slice.screen_head(spec) else "built_head"


def head_of(spec: dict) -> str:
    """The HEAD the build passed: the active slice's `head`, or the run's own `built_head`. Empty when no build has
    passed yet, so the review stops with its reason instead of reading a missing or another lane's commit."""

    seen = oneshot_slice.reading(spec)
    return seen.get("review_head") or seen.get("built_head") or ""


@contextmanager
def seen_at(spec: dict, store):
    """`built_head` checked out detached, hooks off, for the block: the worktree's changes never reach the reviewer."""

    tree, seen, head = tree_of(spec), store.folder / "seen", head_of(spec)   # Git makes the folders; a leftover goes first
    if not head:
        raise ValueError("빌드를 통과한 HEAD 가 없다 — 빌드 검사 뒤에 리뷰한다")
    off = ["git", "-c", f"core.hooksPath={store.folder / 'no-hooks'}", "worktree"]
    gone = lambda: (specs.sh([*off, "remove", "--force", str(seen)], tree, 120), shutil.rmtree(seen, True),   # noqa: E731
                    specs.sh([*off, "prune"], tree, 60))
    gone()
    try:   # an add that fails or times out after registering the checkout is removed as well
        if (done := specs.sh([*off, "add", "--detach", str(seen), head], tree, 300)).returncode:
            raise ValueError(f"리뷰할 HEAD 를 따로 꺼내지 못했다 — {specs.said(done)}")
        yield seen
    finally:
        gone()


def _is_ancestor(tree: Path, older: str, newer: str) -> bool:
    if not older or not newer or older == newer:
        return False
    try:
        return specs.sh(["git", "merge-base", "--is-ancestor", older, newer], tree, 30).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def _verified_anchor(seen_o: dict, tree: Path, base: str, head: str) -> str:
    """Return `built_head` when it already passed preliminary review/gate and is an ancestor of `head`."""

    built_anchor = str(seen_o.get("built_head") or "")
    if not built_anchor or built_anchor in (head, base):
        return ""
    rrsi_hist = (seen_o.get("rrsi") or {}).get("history") or []
    if not any(r.get("head") == built_anchor and (r.get("probe") or (r.get("evaluation") or {}).get("level", 0) >= 1)
               for r in rrsi_hist):
        return ""
    return built_anchor if _is_ancestor(tree, built_anchor, head) else ""


def _probe_anchor(seen_o: dict, tree: Path, base: str, head: str) -> tuple[str, str]:
    """Best incremental anchor for a preliminary review probe (newest reviewed ancestor > verified built_head)."""

    verified = _verified_anchor(seen_o, tree, base, head)
    prev_reviews = seen_o.get("reviews") or []
    last_reviewed = str(prev_reviews[-1].get("head") or "") if prev_reviews else ""
    if last_reviewed and last_reviewed not in (head, base) and _is_ancestor(tree, last_reviewed, head):
        # Prefer the just-reviewed HEAD whenever it is strictly newer than `base` (and `verified`, if any),
        # so follow-up preliminary rounds inspect only the repair delta instead of re-reading 300 KB.
        floor = verified or base
        if not floor or last_reviewed == floor or _is_ancestor(tree, floor, last_reviewed):
            return last_reviewed, "the last independently reviewed HEAD"
    if verified:
        return verified, "the previously verified HEAD"
    return "", ""


def frozen(spec: dict, seen: Path, rules: dict | None = None) -> tuple[str, str, int | None]:
    """`(head, how to read the diff, lines it adds)` for the approved `built_head`: the diff from the slice's base
    (`slice_base`) — the base commit for an unsliced run — written for `pr_diff` in the reviewer's checkout `seen`
    and kept as the record. A moved tree is `MovedError`."""

    tree, store, head = tree_of(spec), oneshot_spec.store(spec["repo"]), head_of(spec)
    if not head:
        raise ValueError("빌드를 통과한 HEAD 가 없다 — 빌드 검사 뒤에 리뷰한다")
    base = oneshot_slice.base(spec)
    seen_o = oneshot_slice.reading(spec)
    is_probe = bool(seen_o.get("review_head"))
    if why := moved(spec, tree, "review_head" if is_probe else "built_head"):
        raise MovedError(why)
    if is_probe:
        anchor, anchor_label = _probe_anchor(seen_o, tree, base, head)
    else:
        anchor = rules["since"] if rules is not None else narrowing(seen_o, tree, base, head)
        anchor_label = "the last reviewed HEAD"
    diff_base = base
    if anchor:
        try:
            inc = specs.sh(["git", "diff", "--no-color", anchor, head], tree, 120)
            if not inc.returncode and inc.stdout.strip():
                done, diff_base = inc, anchor
        except subprocess.TimeoutExpired:
            pass
    if diff_base == base:
        if rules is not None and not is_probe:
            rules.update(changed=None, since=None)
        done = specs.sh(["git", "diff", "--no-color", base, head], tree, 120)
        if done.returncode:
            raise ValueError(f"리뷰할 diff 를 읽지 못했다 — {(done.stderr or '').strip()[-300:]}")
    (store.folder / f"review-{head[:12]}.diff").write_text(done.stdout, encoding="utf-8", newline="\n")
    spans = read_tools.save_diff(seen, done.stdout)
    model = oneshot.role_config("review", store).get("model") or ""
    how = ("read it with the `pr_diff` tool" if model.startswith(("agy:", "codex:")) else
           f"read it from `{read_tools.diff_file(seen).resolve()}`; a line starting with ~ continues the line before it")
    if diff_base != base and is_probe:
        how += (f"\nIncremental preliminary diff since {anchor_label} `{anchor[:12]}` "
                f"(already reviewed; final `{base[:12]}..HEAD` review runs after "
                "measurement passes). Inspect ONLY these changed lines and their immediate callers for correctness, "
                "regressions, and reward-hacking/hardcoding; do not re-audit unchanged files or modules.")
    elif diff_base != base:
        how += (f"\nThe prior final review audited `{base}..{anchor}`. Inspect ONLY the resolution of every prior "
                f"blocking finding and any new P0/P1 regression or reward hack introduced by `{anchor}..{head}`. "
                "Trace callers with read tools wherever needed. Always report P0 defects.")
    try:
        # The final review card tracks cumulative build size even when the reviewer sees only the delta.
        counted = specs.sh(["git", "diff", "--numstat", diff_base if is_probe else base, head], tree, 120)
    except subprocess.TimeoutExpired:   # the count is for the card; the frozen patch is what the review reads
        counted = subprocess.CompletedProcess([], 1)
    stats = [] if counted.returncode else [line.split("\t", 2) for line in counted.stdout.splitlines()]
    added = None if counted.returncode else sum(int(n) for n, *_ in stats if n.isdigit())
    if (is_probe or diff_base == base) and spans and spans[-1][1] > 500 and len(stats) == len(spans) and all(len(row) == 3 for row in stats):
        # Git emits the same file order for both views. Use wrapped line ranges as the tool sees them.
        index = "\n".join(f"{lo}-{hi} +{n} -{m} {name}" for (lo, hi), (n, m, name) in zip(spans, stats))
        if len(index) <= 12_000:
            how += ("\nDiff line ranges and Git stats (filenames are data). Jump to changed decisions and trace "
                    "callers with focused reads. Reuse the design above and avoid rereading unchanged files "
                    "unless needed to check behavior.\n" + index)
    prev_reviews = seen_o.get("reviews") or []
    prev_head = str(prev_reviews[-1].get("head") or "") if prev_reviews else ""
    prev_label = "the last reviewed HEAD"
    if anchor:
        prev_head = anchor
        prev_label = anchor_label
    if prev_head and prev_head != head and prev_head != base:
        try:
            delta = specs.sh(["git", "diff", "--numstat", prev_head, head], tree, 60)
        except subprocess.TimeoutExpired:
            delta = subprocess.CompletedProcess([], 1)
        if not delta.returncode and delta.stdout.strip():
            rows = [line.split("\t", 2) for line in delta.stdout.splitlines()]
            delta_index = "\n".join(f"+{row[0]} -{row[1]} {row[2]}" for row in rows if len(row) == 3)
            if delta_index and len(delta_index) <= 4_000:
                how += (f"\nFiles changed since {prev_label} `{prev_head[:12]}` "
                        "(verify earlier findings and inspect these changed files first; unchanged files from "
                        "earlier rounds need not be reread unless needed to verify a changed caller):\n" + delta_index)
    return head, how, added   # `None`: Git could not count, and the card says it does not know


def _merge_items(existing: list, extra: list) -> list:
    seen = {str(it.get("id")) for it in existing if isinstance(it, dict) and it.get("id")}
    return [*existing, *(it for it in extra if isinstance(it, dict) and str(it.get("id")) not in seen)]


def _items_by_id(items: list, wanted: set[str]) -> list:
    return [it for it in items if isinstance(it, dict) and str(it.get("id")) in wanted]


def _extra_fix_design(spec: dict, design: dict, reqs: list[dict], ctx: dict) -> tuple[dict, list[dict]]:
    full = (spec.get("oneshot") or {}).get("design") or {}
    extra_mods = _items_by_id(full.get("modules") or [], set(ctx["modules"]))
    call_ids = set(ctx["calls"]) | {str(c) for m in extra_mods for c in m.get("calls") or []}
    extra_out = _items_by_id(full.get("outside") or [], call_ids)
    req_ids = set(ctx["requirements"]) | {
        str(d) for m in extra_mods for d in m.get("depends_on") or [] if str(d).startswith("R")
    }
    extra_reqs = _items_by_id(spec.get("requirements") or [], req_ids)
    merged_design = dict(design)
    if extra_mods:
        merged_design["modules"] = _merge_items(list(design.get("modules") or []), extra_mods)
    if extra_out:
        merged_design["outside"] = _merge_items(list(design.get("outside") or []), extra_out)
    return merged_design, _merge_items(list(reqs), extra_reqs)


def _review_part(spec: dict) -> tuple[dict, list[dict], dict]:
    design, reqs = oneshot_slice.part(spec)
    slice_ = oneshot_slice.current(spec)
    if modules := oneshot_slice.revision_modules(spec["oneshot"]):
        design, reqs = _extra_fix_design(spec, design, reqs, {"modules": modules, "calls": [], "requirements": []})
        return design, reqs, {"revision_modules": modules}
    if not slice_.get("resume_slice"):
        return design, reqs, {}
    plan = None
    worktree = slice_.get("worktree") or ""
    if worktree and Path(worktree).is_dir():
        target = oneshot_slice.find(spec, str(slice_.get("slice") or ""))
        plan = oneshot_fix._load_plan_for_fix(specs.sh, Path(worktree), target, slice_)
    ctx = oneshot_measure_scope.fix_measure_context(spec, plan)
    if not (ctx["is_measure_fix"] and ctx["modules"]):
        return design, reqs, ctx
    merged_design, merged_reqs = _extra_fix_design(spec, design, reqs, ctx)
    return merged_design, merged_reqs, ctx


def _compact_probe_design(o: dict, seen: dict, design: dict, reqs: list[dict],
                          fix_ctx: dict, how: str) -> tuple[str, str]:
    """On large frontier preliminary probes, inline full JSON for active/touched items and a
    compact 1-line ID index for untouched items (full contract lives in `docs/design/`)."""

    raw_design = json.dumps(design, ensure_ascii=False)
    raw_reqs = json.dumps(reqs, ensure_ascii=False)
    if len(raw_design) + len(raw_reqs) <= 24_000:
        return raw_design, raw_reqs
    from .oneshot_tell import retell_history
    row = oneshot_slice.current({"oneshot": o})
    focus = {str(i) for key in ("modules", "tests", "requirements") for i in row.get(key) or ()}
    if row:
        # part() has already resolved implicit test ownership for older designs.
        focus.update(str(t["id"]) for t in design.get("tests") or [] if t.get("id"))
    recent, refs = retell_history(o)
    if recent:
        focus.update(recent[-1].get("changed") or ())
    for group in design.values():
        if isinstance(group, list):
            for item in group:
                if isinstance(item, dict) and item.get("id") in focus:
                    focus.update(str(d) for d in item.get("depends_on") or () if str(d).startswith("R"))
    brief = (seen.get("last_defect_brief") or {}).get("brief") if isinstance(seen.get("last_defect_brief"), dict) else None
    if isinstance(brief, dict):
        focus.update(str(r) for r in (brief.get("affected_requirements") or ()) if r)
        focus.update(str(b.get("module")) for b in (brief.get("suspected_boundaries") or ()) if isinstance(b, dict) and b.get("module"))
    for rev in reversed(seen.get("reviews") or ()):
        if rev.get("verdict") == "approve":
            break
        for f in blocking(rev, seen):
            focus.update(str(b) for b in (f.get("breaks") or ()) if b)
    for k in ("revision_modules", "modules", "requirements"):
        focus.update(str(x) for x in (fix_ctx.get(k) or ()) if x)
    # Also mark any design item whose id or name/test_name appears in the incremental diff summary `how`.
    how_l = how.lower()
    by_id: dict[str, dict] = {}
    for items in design.values():
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and it.get("id"):
                    iid = str(it["id"])
                    by_id[iid] = it
                    tokens = [iid, str(it.get("name") or ""), str(it.get("test_name") or "")]
                    if any(len(t) >= 3 and t.lower() in how_l for t in tokens):
                        focus.add(iid)
    # Include direct `calls` (outside/peer modules) of focused modules without pulling every
    # unrelated requirement from shared core modules into full JSON on a preliminary probe.
    for iid in list(focus):
        if it := by_id.get(iid):
            for dep in (it.get("calls") or ()):
                if isinstance(dep, str) and dep and not dep.startswith("R"):
                    focus.add(dep)
    if not focus:
        return raw_design, raw_reqs
    compact_design: dict[str, object] = {}
    omitted_design = 0
    for sec, items in design.items():
        if not isinstance(items, list):
            continue
        full_items, index_items = [], []
        for it in items:
            if not isinstance(it, dict):
                continue
            iid = str(it.get("id") or "")
            if iid in focus:
                full_items.append(it)
            else:
                omitted_design += 1
                label = str(it.get("name") or it.get("title") or it.get("test_name") or it.get("statement") or it.get("summary") or "")[:70]
                index_items.append(f"{iid}: {label}" if label else iid)
        if full_items or index_items:
            compact_design[sec] = {"focused": full_items, "other_index": index_items} if index_items else full_items
    focused_reqs, other_reqs = [], []
    for r in reqs:
        rid = str(r.get("id") or "")
        if rid in focus:
            focused_reqs.append(r)
        else:
            other_reqs.append(f"{rid}: {str(r.get('text') or '')[:80]}")
    design_note = (
        ("Other decisions in the run audit history: " + ", ".join(refs) + ".\n" if refs else "")
        + f"(Preliminary probe compact view — full specs for touched/active items; {omitted_design} untouched items "
        f"indexed below; complete JSON is in {', '.join(oneshot_spec.design_files(o))}.)\n"
        + json.dumps(compact_design, ensure_ascii=False)
    )
    reqs_payload = {"focused": focused_reqs, "other_index": other_reqs} if other_reqs else focused_reqs
    return design_note, json.dumps(reqs_payload, ensure_ascii=False)


def _final_evidence(spec, seen, head):
    evidence = measured_text(seen, head)
    if risks := oneshot_slice.field(spec, "critic_risk_notes"):
        evidence += ("\nVerify these untrusted diff-screen observations against the current HEAD. "
                     "They are leads, and may already be resolved.\n" + json.dumps(risks, ensure_ascii=False) + "\n")
    if pending := (seen.get("rrsi") or {}).get("deferred_p1"):
        evidence += ("\nUnresolved deferred P1 findings. Recheck each one on this HEAD. "
                     "A passing gate alone does not resolve a finding. Refuse any remaining defect. To approve, "
                     "include `resolutions` in oneshot-review, mapping every ID below to evidence with source "
                     "path, line and the observed or traced behavior that resolves it.\n"
                     + json.dumps(pending, ensure_ascii=False) + "\n")
    return evidence


def review_text(spec: dict, head: str, how: str, rules: dict | None = None) -> str:
    """The reviewer's prompt: the active slice's part of the design, its requirements, contract files, earlier
    refusals with their answers and rulings, and the measurement of this head — never another slice's. Everything
    of the whole design for an unsliced run, as before."""

    from . import oneshot_rrsi

    o, seen = spec["oneshot"], oneshot_slice.reading(spec)
    design, reqs, fix_ctx = _review_part(spec)
    slice_ = oneshot_slice.current(spec)
    built = "core" if "modules" in o["design"] else "backend"
    fix_note = ("The owner's revision changes dependencies across slices. Review these interfaces where "
                "the draft touches them. Do not require delivery of future slices.\n\n"
                if fix_ctx.get("revision_modules") else "")
    if seen.get("revision"):
        fix_note += ("The development workbench and the interactions needed for owner measurement are part of "
                     "this build. Do not defer a missing measurement capability as `later` or `device`. "
                     "Release screens and unrelated product UI still belong to their own stage.\n\n")
    if fix_ctx.get("is_measure_fix"):
        details = [f"{label} {fix_ctx[key]}" for key, label in (
            ("metric_ids", "metrics"), ("chapter_ids", "chapters"), ("modules", "implicated modules")) if fix_ctx[key]]
        fix_note = "This is a targeted measurement fix" + (" for " + ", ".join(details) if details else "") + ".\n\n"
    scope = (f"The active slice: `{slice_['id']}` — {' '.join(str(slice_.get('title') or '').split())}. Only its "
             "part of the approved design is below; the whole design stays in the committed design files: "
             f"{', '.join(oneshot_spec.design_files(o))}.\n\n" + fix_note if slice_ else "")
    where = "the slice base" if slice_ else "the base commit"
    base = (rules or {}).get("since") or oneshot_slice.base(spec)
    empty_diff_note = (
        "\n\nNote: `slice_base..HEAD` has zero changes because the builder reports this slice is already "
        "implemented on `main`. Inspect the actual files in the checkout for every module and requirement of "
        "this slice. Refuse with concrete P1 findings if anything is missing or incomplete; approve only if "
        "the existing code at HEAD genuinely satisfies every requirement of this slice."
        if slice_ and head == oneshot_slice.base(spec) else ""
    )
    if empty_diff_note and slice_.get("resume_slice"):
        empty_diff_note = (
            "\n\nThis targeted fix has zero changes. Treat the original report as evidence only:\n"
            f"{json.dumps(slice_.get('implicated_by'), ensure_ascii=False)}\n"
            "Inspect the checkout and verification results. Approve only if the environment blocker is resolved "
            "or the defect is already fixed on `main`. If the defect remains, refuse with a concrete P1 finding "
            "so the builder must commit a fix."
        )
    is_probe = bool(seen.get("review_head"))
    tier = oneshot_harness.profile(o, "review")["tier"]
    if is_probe and tier == "frontier":
        design_blob, reqs_blob = _compact_probe_design(o, seen, design, reqs, fix_ctx, how)
    else:
        design_blob = json.dumps(design, ensure_ascii=False)
        reqs_blob = json.dumps(reqs, ensure_ascii=False)
    evidence = _final_evidence(spec, seen, head) if not is_probe else (
        "\nPreliminary independent review before real measurement. "
        + ("Only the quick local contract passed. " if seen.get("review_runner") else "Server tests are pending. ")
        + "Inspect the code and test selection. Approval requests the full gate, measurement and a "
          "fresh final review. Do not infer runtime success or refuse for pending measurements.\n")
    if (rules or {}).get("probe"):
        evidence += ("On approval include a top-level Korean `probe` in oneshot-review. State your strongest "
                     "concrete counterexample attempt, the changed source path and line, and why the code handles "
                     "it. If it actually breaks the contract, refuse with findings and `repro` instead.\n")
    return (f"Review HEAD `{head}` of this repository's {built} build.\n\n" + scope + oneshot_slice.plan_context(spec, slice_) +
            f"The approved design:\n\n{design_blob}\n\nThe requirements:\n\n"
            f"{reqs_blob}\n\nThe environment profile and the stack:\n\n"
            f"{environment(o)}\n\nThe pinned contract tests, unchanged since "
            f"`{seen.get('tests_head', '')}`: {', '.join(seen.get('contract') or [])}.\n\nThe diff from {where} "
            f"`{base}` to HEAD: {how}.\n" + evidence + empty_diff_note
            + oneshot_sla_timeout.review_advisory(spec, head, base, design, reqs)
            + earlier_text(seen.get("reviews") or []) + answers_text(seen)
            + rulings_text(seen, compact=is_probe or tier == "frontier")
            + oneshot_rrsi.review_pruned_text(seen) + "\n"
            + ROUNDS_PROMPT.replace("{kinds}", ", ".join(kinds_of(o))) + rules_text(rules or {})
            + oneshot_rrsi.evaluation_prompt(
                reqs,
                is_probe=is_probe,
                review_round=len(seen.get("reviews") or ()) + 1,
                harness_tier=tier,
            ))


def answers_text(o: dict) -> str:
    """What the builder answered with evidence instead of a change, round by round: the reviewer's memory of
    the other side, so an answered finding is rebutted or left out, never repeated in new words."""

    if not (given := o.get("answers")):
        return ""
    return ("\nThe builder's answers to earlier refusals, each with the requirement a change would break and the "
            f"test it committed to pin the behaviour it defends:\n\n```json\n{json.dumps(given, ensure_ascii=False)}\n```\n")


def _short_ruling(text: str, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else clean[:limit].rstrip() + "…"


def rulings_text(o: dict, *, compact: bool = False) -> str:
    lines = []
    for a, r in (o.get("rulings") or {}).items():
        automatic = r.get("by") == "arbiter"
        prefix = "[자동 중재] " if automatic else "[주인 결정] "
        decision = "중재 설계" if automatic and r["keep"] == "owner" else KEEPS[r["keep"]]
        note = _short_ruling(r.get("note") or "", 100) if compact else (r.get("note") or "")
        line = f"- `{r.get('area') or a}`: {prefix}{decision}" + (f" — {note}" if note else "")
        if checks := r.get("verification"):
            if compact:
                head_check = _short_ruling(checks[0], 130)
                extra = f" (+{len(checks) - 1}건)" if len(checks) > 1 else ""
                line += f" (검증: {head_check}{extra})"
            else:
                line += " (검증 조건: " + "; ".join(checks) + ")"
        lines.append(line)
    lines.extend(f"- `{r['area']}`: keep only the `fake` in `{path}` — {_short_ruling(r['note'], 100) if compact else r['note']}"
                 for files in (o.get("fake_rulings") or {}).values() for path, r in files.items())
    if not lines:
        return ""
    return "\nThese binding rulings are part of the approved design:\n\n" + "\n".join(lines) + "\n"


def anchors(spec: dict) -> set[str]:
    """The ids a P1 may say it breaks: the active slice's design items and the requirements they depend on, through
    the requirements those depend on (the whole design's for an unsliced run). A requirement nothing of that
    design reaches is not this build's to meet."""

    design, _, _ = _review_part(spec)
    items = [it for v in design.values() if isinstance(v, list) for it in v if isinstance(it, dict)]
    under = {str(r["id"]): [str(d) for d in r.get("depends_on") or []] for r in spec.get("requirements") or []}
    reached, todo = set(), [str(d) for it in items for d in it.get("depends_on") or [] if str(d).startswith("R")]
    while todo:
        if (r := todo.pop()) not in reached:
            reached.add(r)
            todo += under.get(r, [])
    # `CAP` is the approved capability list itself: a permission no capability names breaks it, though no
    # item of the design does. Only a kind with platform permissions has one.
    platform = {"CAP"} if set(kinds_of(spec["oneshot"])) & set(DEVICE_KINDS) else set()
    return {str(it["id"]) for it in items if it.get("id")} | reached | platform


def blocking(found: dict, o: dict | None = None) -> list[dict]:
    return [found["findings"][i] for i in blocking_indices(o or {}, found)]


def narrowing(o, tree, base, head):
    """Only an independently audited ancestor in this lane can cover the unchanged prefix."""
    if o.get("review_head"):
        return ""
    for r in reversed(o.get("reviews") or []):
        if r.get("is_probe") or r.get("probe") or r.get("focus") == "probe":
            continue
        prev = r.get("head")
        if r.get("verdict") != "refuse" or not blocking(r, o) or prev in (base, head):
            return ""
        # Legacy preliminary refusals lacked a flag and did not run a measurement.
        if "is_probe" not in r and o.get("measures") and not any(
                m.get("head") == prev and m.get("status") in ("passed", "owner") for m in o["measures"]):
            continue
        return prev if _is_ancestor(tree, prev, head) and _is_ancestor(tree, base, prev) else ""
    return ""


def changed_lines(tree: Path, since: str, head: str) -> dict[str, list[tuple[int, int]]] | None:
    """Each file's lines `since..head` changed, as inclusive ranges on HEAD's side; `None` when Git cannot say."""

    try:
        done = specs.sh(["git", "-c", "core.quotePath=false", "diff", "--no-color", "--no-ext-diff", "-U0",
                         "--src-prefix=a/", "--dst-prefix=b/", since, head], tree, 120)
    except subprocess.TimeoutExpired:   # the narrowing is optional: the frozen patch is read whole instead
        return None
    if done.returncode:
        return None
    ranges, path, header = {}, None, False
    for line in done.stdout.splitlines():
        if line.startswith("diff --git "):   # a file's headers until its first hunk: never a content line
            path, header = None, True
        elif header and line.startswith("+++ "):
            name = line[4:].rstrip("\t")   # Git ends a path holding a space with a tab
            if name.startswith('"') and name.endswith('"'):
                name = unquoted(name[1:-1])
            path = name[2:] if name.startswith("b/") else None   # `/dev/null`: the file is gone
        elif line.startswith("@@") and (m := re.match(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@", line)):
            header, start, count = False, int(m[1]), int(m[2] or 1)
            if path:   # a deletion (`count` 0) after line `start` touches it and the line that follows
                ranges.setdefault(path, []).append((max(start, 1), start + count - 1) if count else
                                                    (max(start, 1), start + 1))
    return ranges


ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def unquoted(text: str) -> str:
    """A path Git quoted: its C escapes and octal bytes read back to bytes, literal UTF-8 kept, then decoded."""

    out, i = bytearray(), 0
    while i < len(text):
        if text[i] == "\\" and i + 1 < len(text):
            if text[i + 1] in ESCAPES:
                out.append(ESCAPES[text[i + 1]])
                i += 2
                continue
            if text[i + 1:i + 4].isdigit() and len(text[i + 1:i + 4]) == 3:
                out.append(int(text[i + 1:i + 4], 8) & 0xFF)
                i += 4
                continue
        out += text[i].encode("utf-8")
        i += 1
    return out.decode("utf-8", "replace")


def touched(location: str, changed: dict[str, list[tuple[int, int]]]) -> bool:
    m = re.match(r"\s*`?(.+?):(\d+)", location)
    return bool(m) and any(a <= int(m[2]) <= b for a, b in changed.get(canonical(m[1]), []))


def pinned(root: Path, file: str, pins) -> bool:
    """`file` is one of the pinned contract tests `pins`, each read in the same checkout: the same file on disk,
    however either is spelled (`./`, letter case on Windows), and never another file that only looks alike. False
    only once the file is known to differ from every pin: a lookup or comparison the disk will not settle raises
    ValueError, so the verdict is asked again rather than a pinned fake passing to the build."""

    if (target := faked_file(root, file)) is None:
        raise ValueError(f"`fake` 발견의 `file` {file!r} 을 읽은 체크아웃에서 다시 찾지 못했다")
    unsettled = []
    for pin in pins:
        try:
            if (path := faked_file(root, pin)) is not None and os.path.samefile(target, path):
                return True
        except OSError:
            path = None
        if path is None:
            unsettled.append(pin)
    if unsettled:
        raise ValueError(f"고정한 계약 테스트 {unsettled!r} 를 읽은 체크아웃에서 읽지 못해 `fake` 발견이 그중 하나인지 가리지 못했다")
    return False


def canonical(path: str) -> str:
    """A worktree-relative path in one spelling: `./a\\b/../c` is `a/c`, as Git writes it."""

    return posixpath.normpath(path.strip().replace("\\", "/"))


def ruled(spec: dict, tree: Path, head: str) -> dict:
    """What this round's verdict must meet, adapted to the rounds before it (`verdict_of`): the ids a P1 names,
    the areas refused twice that now need `repro`, and, while the repairs do not converge, the lines changed
    since the last review that a new area's P1 must point at. P0 bypasses narrowing. The rounds, answers and
    rulings are the active slice's own."""

    o = oneshot_slice.reading(spec)
    design, _, ctx = _review_part(spec)
    tests = [t for t in design.get("tests") or [] if isinstance(t, dict) and t.get("id")]
    reviews = o.get("reviews") or []
    rounds: dict[str, set[int]] = {}
    for f in refusals(reviews):
        rounds.setdefault(area_of(f), set()).add(f["round"])
    rounds.pop("", None)
    since = narrowing(o, tree, oneshot_slice.base(spec), head)
    changed = (changed_lines(tree, since, head) or None) if since else None
    # The answers to the last refusal: each is met by a rebuttal, or its finding is left out.
    answered = {area_of(a) for a in o.get("answers") or [] if a.get("round") == len(reviews)} - {""}
    ruled = {a for a, r in (o.get("rulings") or {}).items() if r.get("keep") == "build"}
    return {"probe": bool(o.get("review_head") and o.get("rrsi")),
            "deferred_p1": {} if o.get("review_head") else (o.get("rrsi") or {}).get("deferred_p1") or {},
            "anchors": anchors(spec), "known": set(rounds), "repeated": {a for a, n in rounds.items() if len(n) >= 2},
            "changed": changed, "since": since if changed else None, "final_delta": True,
            "answered": answered, "ruled": ruled, "fake_rulings": o.get("fake_rulings"), "kinds": set(kinds_of(spec["oneshot"])),
            "tests": {str(t["id"]) for t in tests}, "fake_cases": oneshot_fake.review_cases(spec, tests, ctx)}


def rules_text(rules: dict) -> str:
    said = ""
    if rules.get("anchors"):
        said += f"\nThe ids a P0 or P1 finding's `breaks` may name: {', '.join(sorted(rules['anchors']))}.\n"
    if rules.get("repeated"):
        said += ("\nThese areas were refused in two rounds or more: " + ", ".join(f"`{a}`" for a in sorted(rules["repeated"]))
                 + ". A P0 or P1 finding in one of them carries `repro`: the ordinary inputs or actions, in order, and "
                 "the wrong result they give, so the builder can turn it into a failing test.\n")
    if rules.get("changed") is not None:
        spans = "; ".join(f"{p}: " + ", ".join(f"{a}-{b}" for a, b in r) for p, r in sorted(rules["changed"].items()))
        said += ("\n" + ("Repeated areas are not converging. " if rules.get("repeated") else "")
                 + f"This round checks changes since `{rules['since']}`. A P1 in a new area must point at a changed "
                 "line or give a concrete `repro` naming the changed file and demonstrating how its change "
                 "broke the direct caller. Otherwise it is P2. P0 always blocks. "
                 f"The changed lines: {spans or 'none'}.\n")
    return said + oneshot_fake.case_rules_text(rules)


STUCK = 3   # refusals of one area after which the build replaces its mechanism instead of patching the next case


def refusals(reviews: list[dict]) -> list[dict]:
    """Every blocking finding of the refusals, oldest first, numbered by round."""

    return [{"round": n, **({"area": f["area"]} if area_of(f) else {}),   # a record from before areas has none
             **{k: f[k] for k in ("severity", "location", "reason")}}
            for n, r in enumerate(reviews, 1) if r["verdict"] == "refuse"
            for f in r["findings"] if f["severity"] != "P2" and not waits(f)]


def _compact_earlier_refusals(past: list[dict]) -> tuple[list[dict], int]:
    """Keep recent refusal rounds + one compact summary per recent older area; elide ancient churn."""

    if len(past) <= 1:
        return past, 0
    latest_round = max(f["round"] for f in past)
    latest_by_area: dict[str, int] = {}
    for f in past:
        if area := area_of(f):
            latest_by_area[area] = max(latest_by_area.get(area, 0), f["round"])
    if len(past) <= 6:
        compact: list[dict] = []
        for f in past:
            area = area_of(f)
            if f["round"] == latest_round:
                compact.append(f)
                continue
            reason = str(f.get("reason") or "")
            limit = 160 if area and latest_by_area.get(area) != f["round"] else 240
            compact.append(f if len(reason) <= limit else {**f, "reason": reason[:limit].rstrip() + "…"})
        return compact, 0
    # Long history: keep ALL findings from the last 3 refusal rounds + at most 1 newest finding for
    # up to 8 distinct older areas not already present in the last 3 rounds.
    recent_rounds = sorted({f["round"] for f in past})[-3:]
    recent_set = set(recent_rounds)
    recent_areas = {area_of(f) for f in past if f["round"] in recent_set and area_of(f)}
    older_latest: list[dict] = []
    seen_older: set[str] = set()
    for f in reversed(past):
        area = area_of(f)
        if f["round"] in recent_set or not area or area in recent_areas or area in seen_older:
            continue
        seen_older.add(area)
        reason = str(f.get("reason") or "")
        older_latest.append(f if len(reason) <= 140 else {**f, "reason": reason[:140].rstrip() + "…"})
        if len(older_latest) >= 8:
            break
    older_latest.reverse()
    recent_kept: list[dict] = []
    for f in past:
        if f["round"] not in recent_set:
            continue
        if f["round"] == latest_round:
            recent_kept.append(f)
        else:
            reason = str(f.get("reason") or "")
            recent_kept.append(f if len(reason) <= 200 else {**f, "reason": reason[:200].rstrip() + "…"})
    kept = [*older_latest, *recent_kept]
    return kept, max(0, len(past) - len(kept))


def earlier_text(reviews: list[dict]) -> str:
    """The reviewer's memory: recent/active refusals, so a fixed one is checked, not found again in new words."""

    past, omitted = _compact_earlier_refusals(refusals(reviews))
    if not past:
        return ""
    omit_note = f"\n({omitted} older superseded/resolved refusal entries omitted to keep focus on active areas.)\n" if omitted else ""
    return (f"\nEarlier refusals of this build, oldest first; the builder has tried to fix each since:\n\n```json\n"
            f"{json.dumps(past, ensure_ascii=False)}\n```\n{omit_note}\nCheck each against this HEAD first. Leave out one the "
            "code now fixes; one that still holds, or that a fix moved elsewhere in the same mechanism, keeps that "
            "earlier finding's `area`, word for word; one listed without an `area` gets one of yours, the same "
            "for every finding of its mechanism.\n")


def deferrable(spec: dict) -> dict[str, set[str]]:
    """Each kind of the run that runs on a device, with the requirements that apply to it: where a finding
    only that device can show may wait (`docs/plans/oneshot/9-kinds.md`, "The backend review and what only a
    device can show"). A web app has none."""

    kinds = kinds_of(spec["oneshot"])
    return {k: {r["id"] for r in spec.get("requirements") or [] if k in (r.get("kinds") or kinds)}
            for k in kinds if k in DEVICE_KINDS}


def deferred(f: dict, devices: dict[str, set[str]]) -> bool:
    """`f`'s `device` names a P0 or P1 finding's kind with a device, a requirement of that kind, a check, and,
    for a kind with `SOURCES`, where that check reads its evidence; a kind without them names none."""

    d = f["device"]
    return f["severity"] != "P2" and isinstance(d, dict) and d.get("kind") in devices \
        and d.get("requirement") in devices[d["kind"]] and isinstance(d.get("check"), str) and bool(d["check"].strip()) \
        and (d.get("source") in SOURCES[d["kind"]] if d["kind"] in SOURCES else "source" not in d) \
        and (not oneshot_desktop.postcondition(d.get("expect")) and not oneshot_desktop.action(d.get("act"))
             and "observe" not in d if d.get("source") == "look" else
             not oneshot_desktop.action(d.get("act")) and not oneshot_desktop.observed(d.get("observe"))
             and "expect" not in d if d.get("source") == "owner" else not {"expect", "act", "observe"} & set(d))


def _shape_finding(f: dict, rules: dict | None) -> dict:
    item = {
        **{k: f[k] for k in ("location", "severity", "reason", "evidence")},
        **({"area": " ".join(str(f["area"]).split())} if area_of(f) else {}),
        **({k: f[k] for k in ("breaks", "repro", "rebuttal", "fake", "design_conflict",
                              "blocking_basis", "recall_risk") if f.get(k)}),
    }
    if f.get("fake") and (rules or {}).get("seen"):
        item.update(file=f["file"], pinned=pinned(rules["seen"], f["file"], rules.get("contract") or ()))
    if "later" in f:
        item["later"] = {k: str(f["later"][k]).strip() for k in ("kind", "what")}
    if "device" in f:
        item["device"] = {k: f["device"][k] for k in ("kind", "requirement", "check", "source", "act", "expect", "observe")
                          if k in f["device"]}
    return item


def verdict_of(value, head: str, devices: dict[str, set[str]] | None = None, rules: dict | None = None) -> dict:
    """An `oneshot-review` block, checked: a verdict on the HEAD read, findings that justify it, and `rules`
    (`ruled`) met. A P0 or P1 finding marked `device` waits for that kind's device (`devices`, from
    `deferrable`) and blocks nothing."""

    if not isinstance(value, dict) or value.get("verdict") not in ("approve", "refuse"):
        raise ValueError("`oneshot-review` 는 `verdict` 가 approve 나 refuse 인 객체다")
    if value.get("head") != head:
        raise ValueError(f"판정은 읽은 HEAD `{head}` 를 그대로 적어야 한다 — 받은 값 `{value.get('head')}`")
    findings = value.get("findings") or []
    if not isinstance(findings, list) or not all(
            isinstance(f, dict) and f.get("severity") in SEVERITIES
            and all(isinstance(f.get(k), str) and f[k].strip() for k in ("location", "reason", "evidence"))
            for f in findings):
        raise ValueError("`findings` 마다 `location`, `severity`(P0·P1·P2), `reason`, `evidence` 가 있어야 한다")
    if any("fake" in f and not (f["severity"] == "P1" and isinstance(f["fake"], str) and f["fake"].strip()
                                and "device" not in f and "later" not in f) for f in findings):
        raise ValueError("`fake` 는 테스트 파일 안의 가짜를 짚은 P1 발견에만 붙고, 그 가짜가 대신하는 것을 적는다 — "
                         "지금 고칠 것이라 `device` 나 `later` 로 미루지 못한다")
    if any("device" in f and "later" in f for f in findings):
        raise ValueError("발견 하나에 `device` 와 `later` 를 함께 붙이지 않는다")
    if any("later" in f and not later_ok(f, (rules or {}).get("kinds")) for f in findings):
        raise ValueError("`later` 는 P1 발견에만 붙고, 그 수정이 들어갈 이 실행의 종류 `kind` 와 그 종류의 빌드에서 할 일 "
                         "`what` 을 적는다 — 이 빌드의 코드로 고칠 수 있는 것은 미루지 못한다")
    if any("device" in f and not deferred(f, devices or {}) for f in findings):
        raise ValueError("`device` 는 P0·P1 발견에만 붙고, 기기가 있는 종류(" + (", ".join(devices or {}) or "이 실행엔 없다")
                         + "), 그 종류에 걸린 요구, 기기에서 볼 `check` 를 적는다 — PC 앱(`desktop`)은 `source` 로 "
                         "`look`(UI Automation 상태) 이나 `owner`(주인 화면에서만 보이는 캡처·합성) 를 적고, 둘 다 "
                         "아니면 미루지 못한다. `look` 은 결과를 낼 동작 `act`(action, 컨트롤의 `AutomationId` id, "
                         "set_value 의 value) 와 결과 `expect`(요소의 id 에 name, value, toggle 중 하나 이상) 를 적고, "
                         "주 창이 가진 창이면 둘에 `in: owned` 를 단다. `owner` 는 캡처를 시작할 동작 `act` 와 볼 것 "
                         "`observe`(앱이 캡처한 것을 내놓는 `report` 의 요소 id 나 데이터 폴더의 file 과 캡처하는 곳 from, 또는 캡처에 "
                         "보여야 할 것 `shows` 를 단 `window` 나 `composition`) 를 적는다. 안드로이드는 `source` 를 적지 않는다")
    serious = [f for f in findings if f["severity"] != "P2" and not waits(f)]
    blocking_all = [f for f in findings if f["severity"] != "P2"]   # one handed to a later build or a device too:
    if not all(area_of(f) for f in blocking_all):                   # the owner's rulings match it by its area
        raise ValueError("P0·P1 발견마다 그것이 걸린 동작 방식의 이름 `area` 를 적는다")
    check_findings(blocking_all, rules)
    if rules and rules.get("final_delta") and rules.get("changed") and serious:
        findings = [({**f, "severity": "P2"} if f["severity"] == "P1" and not waits(f)
                     and area_of(f) not in rules["known"] and not touched(f["location"], rules["changed"])
                     and not any(path in (f.get("repro") or "") for path in rules["changed"]) else f) for f in findings]
        serious = [f for f in findings if f["severity"] != "P2" and not waits(f)]
        if not serious:
            value = {**value, "verdict": "approve"}
    if value["verdict"] == "approve" and serious:
        raise ValueError("P0·P1 발견이 있는데 승인했다")
    if value["verdict"] == "refuse" and not serious:
        raise ValueError("거부에는 P0·P1 발견이 하나 이상 있어야 한다")
    out_findings = [_shape_finding(f, rules) for f in findings]
    if rules and rules.get("seen") and rules.get("spec"):
        oneshot_fake.annotate_fakes(rules["spec"], rules["seen"], out_findings, rules.get("fake_cases"))
    result = {"verdict": value["verdict"], "head": head, "findings": out_findings}
    if value["verdict"] == "approve" and (pending := (rules or {}).get("deferred_p1")):
        proof = value.get("resolutions")
        if not isinstance(proof, dict) or any(not isinstance(proof.get(k), str) or not proof[k].strip() for k in pending):
            raise ValueError("보류된 P1마다 현재 HEAD의 해결 근거를 resolutions에 적으세요.")
        result["resolutions"] = {k: proof[k].strip() for k in pending}
    if (rules or {}).get("probe") and value["verdict"] == "approve":
        probe = value.get("probe")
        if not isinstance(probe, str) or not probe.strip():
            raise ValueError("승인 전 검토한 반례와 소스 위치, 이를 막는 근거를 `probe`에 적으세요.")
        result["probe"] = probe.strip()
    return result


def later_ok(f: dict, kinds) -> bool:
    later = f["later"]
    return f["severity"] == "P1" and isinstance(later, dict) and later.get("kind") in (kinds or set()) \
        and isinstance(later.get("what"), str) and bool(later["what"].strip())


def check_findings(findings: list[dict], rules: dict | None) -> None:
    for f in findings:
        fidelity.finding(f, rules)
        if rules:
            held(f, rules)


def held(f: dict, rules: dict) -> None:
    """`ValueError` when a blocking finding `f` does not meet this round's `rules`; the reviewer is asked again."""

    if ruled_out(rules, f) or (area_of(f) in rules.get("ruled", ()) and f["severity"] == "P1"):
        raise ValueError(f"주인이 `{f['area']}` 를 빌더 쪽으로 정했다 — 그 결정에 맞서는 발견은 P0 이 아니면 P2 로 적는다")
    rebuttal = f.get("rebuttal")
    if rebuttal is not None and not (isinstance(rebuttal, str) and rebuttal.strip()):
        raise ValueError("`rebuttal` 은 빌더의 증거가 왜 맞지 않는지 적은 비어 있지 않은 글이다")
    if area_of(f) in rules.get("answered", ()) and not rebuttal:
        raise ValueError(f"빌더가 증거로 답한 영역 `{f['area']}` 의 발견은 `rebuttal` 에 그 증거가 왜 맞지 않는지 읽은 줄이나 "
                         "실측을 들어 적는다 — 증거가 맞으면 그 발견은 뺀다")
    oneshot_fake.check_breaks(f, rules)
    breaks = f.get("breaks")
    if f.get("fake") and rules.get("seen") and faked_file(rules["seen"], f.get("file")) is None:
        raise ValueError("`fake` 발견은 `file` 에 그 테스트 파일의 저장소 안 경로를 줄 번호 없이 그대로 적는다 — "
                         f"받은 값 {f.get('file')!r} 은 읽은 체크아웃의 파일이 아니다")
    if rules.get("anchors") and f["severity"] == "P1" and not breaks:
        raise ValueError("P1 발견마다 그것이 깨뜨리는 설계 항목·요구 번호를 `breaks` 에 적는다 — 아무것도 "
                         "깨뜨리지 않으면 P2 다")
    repro = f.get("repro")
    if repro is not None and not (isinstance(repro, str) and repro.strip()):
        raise ValueError("`repro` 는 평범한 입력과 순서, 그 결과를 적은 비어 있지 않은 글이다")
    if area_of(f) in rules.get("repeated", ()) and not repro:
        raise ValueError(f"두 회차 넘게 거부된 영역 `{f['area']}` 의 발견은 `repro` 에 평범한 입력과 순서, 그 결과를 적는다")
    if not rules.get("final_delta") and rules.get("changed") is not None and f["severity"] == "P1" and area_of(f) not in rules.get("known", ()) \
            and not touched(f["location"], rules["changed"]) and not (breaks and repro):
        raise ValueError(f"수렴하지 않는 중이라, 처음 나온 영역의 P1 은 `{str(rules['since'])[:12]}` 뒤 바뀐 줄을 "
                         f"가리키거나, 이 HEAD 에서 재현하는 `repro` 를 적는다 — {f['location']} 는 바뀐 줄이 아니다")


def _repair_full_gate(repo: str, store, head: str, why: str):
    failure = store.get().get("last_gate_failure") or {}
    if failure.get("head") != head or failure.get("category") not in ("code_defect", "safety_filter"):
        failure = {"head": head, "ts": time.time(), "category": "code_defect"}
    spec = oneshot_spec.saved(repo, oneshot={**oneshot_build.FULL_GATE_REPAIR,
                                            "last_gate_failure": {**failure, "detail": why}})
    return lambda: oneshot_build.send(repo, "build", build_turn(spec))


def review(repo: str) -> None:
    def body(store, spec, tree):
        seen = oneshot_slice.reading(spec)
        if (candidate := seen.get("review_head")) and oneshot_slice.verifying(spec):
            from . import oneshot_measure
            try:
                plan = oneshot_measure.planned(tree, spec, candidate)
            except (OSError, ValueError) as exc:
                return lambda why=str(exc): rebuild(repo, store, why)
            if oneshot_harness.measure_first_enabled(spec, plan):
                return lambda: _verify_candidate(repo, store, candidate, candidate)
        skip = seen.get("review_head") or zero_diff_fix_skips_measure(spec, tree, seen.get("built_head") or "")
        why = "" if skip else pre_problem(spec, store.folder)
        if why or (not skip and oneshot_slice.verifying(spec) and not measured_text(seen, seen.get("built_head"))):
            # Owner approval survives repairs, but every repaired HEAD needs fresh evidence.
            # An empty verify.measure waives episodes only. Explicit evaluations still apply.
            oneshot_spec.saved(repo, oneshot={"stage": "measure", "attempts": 0})
            store.stop("measure", why or "리뷰하려면 이 빌드의 실측 통과 기록과 원샷 실행의 주인 승인이 필요하다",
                       pre_measure=bool(why))
            return None
        head = seen.get("built_head") or ""
        if _needs_full_gate(oneshot_slice.current(spec), head):
            run = SimpleNamespace(halt=runtime.stopping, verify_head=head, gate_hide={})
            try:
                why = oneshot_build.verify_for_review(tree, run, spec)
            except oneshot_build.SafetyResearchStarted:
                return None
            except oneshot_build.OwnerAction as exc:
                store.stop("block", masked(str(exc), run.gate_hide))
                return None
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                why = str(exc) or type(exc).__name__
            if run.halt.is_set():
                store.stop("restart", "전체 게이트 검사 중 서버가 종료됐습니다.", continue_review=head)
                return None
            if why:
                return lambda: _repair_full_gate(repo, store, head, masked(why, run.gate_hide))
            spec = oneshot_spec.saved(repo, oneshot={**oneshot_build._full_gate_evidence(spec, head),
                                                     "run_cases": spec["oneshot"].get("run_cases")})
        found = verdict(store, spec, tree)
        return None if found is None else lambda: decided(repo, store, oneshot_spec.spec_of(repo), found)

    quick = oneshot_slice.reading(oneshot_spec.spec_of(repo)).get("review_head")
    holding(repo, "백엔드 리뷰", body, passed="review_head" if quick else "built_head")


def holding(repo: str, what: str, body, passed: str = "built_head", build: str = "build", again=None) -> None:
    """A stage that reads the worktree holds it, as a work turn does, so no other turn writes the tree it
    reads. `body(store, spec, tree)` runs on the HEAD the build passed (`passed` names it; a moved tree
    goes back to the `build` stage), on a clean tree, and returns the
    callable that saves its result, or `None` after stopping; the tree is checked again before that is
    called. A moved tree goes back to the build's checks, through `again(repo, store, why, build)` when
    the stage decides that against a stop itself. A callable the save returns runs once the tree
    is let go: the refusal's build turn, or the next stage's worker, which then holds the tree itself
    (it returns true). Otherwise the instruction the person queued for this worktree meanwhile goes, as after any turn."""

    store = oneshot_spec.store(repo)
    spec = oneshot_spec.spec_of(repo)
    passed = passed_of(spec, passed)
    tree = tree_of(spec, passed)
    try:
        release = hold(work._busy, work_lock, str(tree), "작업트리를 다른 턴이 쓰고 있다", kind="turn")
    except HTTPException as exc:   # whoever holds it sends the queued instruction when it lets go
        store.stop("block", f"{exc.detail} — 끝난 뒤 [재개] 로 {what}을 다시 한다")
        return
    passed_on = False
    try:
        following = None
        try:   # what `again` returns runs once the tree is let go, as a save's does
            if why := moved(spec, tree, passed):
                following = (again or rebuild)(repo, store, why, build)
            elif (save := body(store, spec, tree)) is None:
                return
            elif why := moved(spec, tree, passed):
                following = (again or rebuild)(repo, store, f"{what} 동안 작업트리가 바뀌었다 — {why}", build)
            else:
                following = save()
        finally:
            release()
        if not oneshot_spec.pause_worker(store) and callable(following):
            passed_on = bool(following())
    finally:   # an exception included: the worker records the stop, and the instruction still goes
        if not passed_on:   # a server going down drops it, as `dispatch` drops one after a stopped turn
            work.dispatch(tree, SimpleNamespace(halt=runtime.stopping, turn=""))


def screen_again(repo: str, store, why: str, build: str = "") -> None:
    """A screen stage's tree moved off `screen.head`: the stage stops with that reason and nothing is bounced to
    the backend `build`; `[재개]` takes `screen.head` from the worktree and runs the stage's check again."""

    store.stop("gate", f"{why} — [재개] 로 화면 단계를 다시 연다")


def again_for(spec: dict):
    """The moved-tree route a screen stage uses: `screen_again` once the screen lane has its own head, else
    `None`, so an unsliced run's split and R2 still go back to the backend build's checks as before."""

    return screen_again if oneshot_slice.screen_head(spec) else None


def approval(repo: str, what: str, then, passed: str = "built_head", build: str = "build", again=None) -> None:
    """An owner's approval holds the worktree as a turn does, on the HEAD the build passed (`passed`).
    A tree another turn holds refuses it (409, the decisions kept), and a moved one goes back to the `build`
    stage's checks before anything is written (or, on the screen lane, stops the stage: `again`).
    `then(store, spec, tree)` returns true when what follows sends the instruction queued for the worktree itself."""

    spec, store = oneshot_spec.spec_of(repo), oneshot_spec.store(repo)
    passed = passed_of(spec, passed)
    tree = oneshot_spec.own_tree(spec)
    if not tree:
        store.stop("folder", oneshot_spec.wrong_tree(spec))
        return
    release = hold(work._busy, work_lock, str(tree), "작업트리를 다른 턴이 쓰고 있다 — 끝난 뒤 다시 승인하라",
                   kind="turn")
    passed_on = False
    try:
        if why := moved(spec, tree, passed):
            (again or rebuild)(repo, store, f"{what} 전에 작업트리가 바뀌었다 — {why}", build)
        else:
            passed_on = bool(then(store, spec, tree))
    finally:
        release()
        if not passed_on:
            work.dispatch(tree, SimpleNamespace(halt=runtime.stopping, turn=""))


def moved(spec: dict, tree: Path, passed: str = "built_head") -> str:
    """Empty when the worktree is the HEAD the build passed (`passed` names it; the active slice's `head` for
    `built_head`, the screen lane's `screen.head` for `screen_head`), with nothing uncommitted, or how it is not."""

    built = oneshot_slice.screen_head(spec) if passed == "screen_head" else oneshot_slice.reading(spec).get(passed)
    head = specs.sh(["git", "rev-parse", "HEAD"], tree).stdout.strip()
    if head != built:
        return f"HEAD `{head[:12]}` 가 빌드를 통과한 `{str(built)[:12]}` 가 아니다"
    return "작업트리에 커밋하지 않은 변경이 있다" if specs.dirty(tree) else ""


def _in_lane(sid: str, fn):
    """`fn` once the worktree is free, still in the slice's lane."""

    def run():
        with oneshot_slice.at(sid):
            return fn()

    return run


def _verify_candidate(repo, store, candidate, head, probe="", *, defer=None):
    if then := oneshot_build.pending_fix(repo):
        return then
    if head != candidate:
        return rebuild(repo, store, "사전 리뷰 결과의 커밋이 바뀌었다")
    # Preliminary approval requests the server gate. It never enters the history of final approvals.
    changes = {"stage": "build", "working": "build", "attempts": 0, "fix": "verify"}
    o = store.get()
    state = o.get("rrsi") or {}
    history = state.get("history") or []
    if defer:
        # A provisional counterexample is not a rejected experiment. Persist it in the same write as verify.
        pending = dict(state.get("deferred_p1") or {})
        pending.update({f"{head}:{i}": defer["findings"][i] for i in blocking_indices(o, defer)})
        state = {**state, "deferred_p1": pending}
        changes.update(rrsi=state, later=later_of(o, defer))
    if probe and history and history[-1]["head"] == head and history[-1]["verdict"] == "pending":
        changes["rrsi"] = {**state, "history": [*history[:-1], {**history[-1], "probe": probe}]}
    oneshot_spec.saved(repo, oneshot=changes)
    return lambda: oneshot_build.send(repo, "build", "", verify_head=head)


_HARD_PROBE_KEYWORDS = (
    "hardcod", "하드코딩", "reward", "리워드", "계약 테스트", "contract test",
    "weaken", "약화", "mock", "stub", "가짜", "secret", "시크릿", "credential",
    "계약", "contract", "fake", "hard-cod", "hard cod", "보상", "security", "보안", "권한", "permission",
    "유출", "손실", "손상", "data loss", "corrupt", "crash", "크래시", "금지", "퇴출", "제외 규칙",
    "excluded", "exclusion", "forbidden", "banned", "unauthorized", "unwired", "배선", "우회", "bypass",
)


def _hard_blocker(f: dict) -> bool:
    if f.get("severity") != "P1" or f.get("fake") or f.get("design_conflict"):
        return True
    if str(f.get("blocking_basis") or "").casefold() in ("runtime", "integrity", "requirement"):
        return True
    text = " ".join(str(f.get(k) or "") for k in ("area", "reason", "evidence", "repro", "blocking_basis")).casefold()
    return any(k in text for k in _HARD_PROBE_KEYWORDS)


def _probe_pingpong_exhausted(o: dict, found: dict) -> str:
    """Stop endless static P1 corner-case ping-pong on preliminary probes (`review_head` set)
    after 2 prior refusals in the SAME `area` so the build advances to real full-gate + measurement
    verification and final review. NEVER bypasses P0, `fake`, design conflicts, or hardcoding/contract issues."""

    if not o.get("review_head") or found.get("verdict") != "refuse":
        return ""
    prev_reviews = o.get("reviews") or []
    if prev_reviews and prev_reviews[-1].get("head") == found.get("head"):
        return ""
    serious = blocking(found, o)
    if not serious:
        return ""
    prior_rounds: dict[str, set[int]] = {}
    cutoff = _last_passed_measure_ts(o)
    for i, rev in enumerate(reversed(prev_reviews)):
        if rev.get("verdict") != "refuse" or float(rev.get("ts") or 0) < cutoff:
            break
        for f in blocking(rev, o):
            if a := area_of(f):
                prior_rounds.setdefault(a, set()).add(i)
    capped_areas: list[str] = []
    for f in serious:
        if _hard_blocker(f):
            return ""
        area = area_of(f)
        if not area or len(prior_rounds.get(area, ())) < 2:
            return ""
        if area not in capped_areas:
            capped_areas.append(area)
    return (
        f"예비 리뷰 동일 영역({', '.join(capped_areas)}) 2회 초과 — 정적 핑퐁을 멈추고 "
        "전체 게이트·실측 실행 결과로 최종 리뷰에서 판정"
    )


def _blockers(review):
    findings = [f for f in review.get("findings", []) if f.get("severity") in ("P0", "P1")]
    counts = tuple(sum(f["severity"] == level for f in findings) for level in ("P0", "P1"))
    ids = [f"{f['severity']}|{f.get('location', '').strip()}|{area_of(f)}" for f in findings]
    return counts, ids


def _review_stalls(o, found):
    prior = (o.get("reviews") or [{}])[-1]
    if prior.get("verdict") != "refuse":
        return {"stalled_cycles": o.get("stalled_cycles", 0)}
    before, previous = _blockers(prior)
    after, current = _blockers(found)
    o = progress.with_previous(o, {"kind": "review", "failed_ids": previous})
    improved = after < before and progress.failure_signature("review", failed_ids=current) not in o["recent_failure_sigs"]
    return progress.record_outcome(o, kind="review", failed_ids=current, improved=improved)


def _first_repair(o, refused):
    return (refused == 1 and not o.get("stalled_cycles") and not o.get("no_commit_stalls")
            and not o.get("no_progress_turns"))


def decided(repo: str, store, spec: dict, found: dict):
    """The verdict applied; what follows once the tree is free: the split's worker, or the refusal's build turn.
    A sliced record's verdict lands on its active slice's record and follows up in that slice's lane."""

    s = oneshot_slice.current(spec)
    if s and not oneshot_slice.lane():   # a direct call (a test, an older caller): the slice's lane owns the write
        with oneshot_slice.at(s["id"]):
            then = decided(repo, store, oneshot_spec.spec_of(repo), found)
        return _in_lane(s["id"], then) if callable(then) else then
    o = spec["oneshot"]
    if o.get("review_head") and found["verdict"] == "approve":
        return _verify_candidate(repo, store, o["review_head"], found["head"], found.get("probe", ""))
    if found["verdict"] == "approve" and _needs_full_gate(s, found.get("head") or ""):
        store.stop("review", "이 HEAD 의 전체 게이트를 확인한 뒤 다시 리뷰합니다.")
        return None
    reviews = [*(o.get("reviews") or []), {**found, "ts": time.time(), "is_probe": bool(o.get("review_head"))}]
    if probe_cap_note := _probe_pingpong_exhausted(o, found):
        return _verify_candidate(repo, store, o["review_head"], found["head"], probe_cap_note, defer=found)
    if then := oneshot_build.pending_fix(repo):
        oneshot_spec.saved(repo, oneshot={"reviews": reviews})
        return then
    if found["verdict"] == "approve" and oneshot_slice.current(spec):
        # A slice's allow: its review recorded, its pull request made ready, then the isolated auto-merge when the
        # owner authorized it at R1 (or the owner's own merge, recorded on the next server read).
        oneshot_spec.saved(repo, oneshot={"stage": "review", "reviews": reviews, "review": found,
                                          "owed": owing(found), "later": later_of(o, found), "evidence_return": None,
                                          "working": None})
        return lambda: (oneshot_build.merge_allowed(repo), True)[1]   # ready transition, merge when authorized
    if found["verdict"] == "approve":
        if fields := evidence_return(o, found):
            oneshot_spec.saved(repo, oneshot={**fields, "reviews": reviews})
            return lambda: oneshot_build.resume(repo)
        # `working` names the split before its worker starts: a server that dies in between leaves it for `recover`.
        oneshot_spec.saved(repo, oneshot={"stage": "split", "reviews": reviews, "owed": owing(found), "evidence_return": None,
                                          "later": later_of(o, found), "working": "split"})
        return lambda: oneshot_spec.handoff(repo, "split") or True   # the split holds the tree itself
    if action := oneshot_fake.plan_review_action(spec, reviews, found):
        if action["mode"] == "auto_rewrite":
            oneshot_spec.saved(repo, oneshot={
                "stage": "tests", "working": "tests", "stopped": None,
                "reviews": reviews, "later": later_of(o, found), "attempts": 0, "fix": None,
                "retell_to": "build", "fake_attempts": action["fake_attempts"],
                "fake_fix": action["fake_fix"],
            })
            return lambda: oneshot_build.send(repo, "tests", oneshot_build.tests_text(oneshot_spec.spec_of(repo)))
        with oneshot._lock:
            store.put(reviews=reviews, working=None, later=later_of(o, found), stopped={
                "reason": "fake", "state": store.get()[store.state],
                "detail": action["detail"], "fake_review": action["fake_review"],
            })
        return None
    refused = int(o.get("refused") or 0) + 1
    if conflicts := conflicted(o, found):   # route technical deadlocks to the arbiter before interrupting the owner
        from . import oneshot_arbiter
        if oneshot_arbiter.eligible(o, conflicts):
            oneshot_spec.saved(repo, oneshot={"stage": "conflict", "reviews": reviews, "refused": refused - 1,
                                              "conflicts": conflicts, "attempts": 0, "working": "arbiter",
                                              "later": later_of(o, found)})
            return lambda: oneshot_arbiter.begin(repo) or True
        oneshot_spec.saved(repo, oneshot={"stage": "conflict", "reviews": reviews, "refused": refused - 1,
                                          "conflicts": conflicts, "attempts": 0, "working": None,
                                          "later": later_of(o, found)})
        return None
    from . import oneshot_convergence as convergence
    counters = _review_stalls(o, found)
    o = {**o, **counters}
    if not _first_repair(o, refused) and convergence.exhausted(o):
        store.put(reviews=reviews, refused=refused, later=later_of(o, found), **counters, fix="review", stage="build")
        why = " / ".join(f"[{f['severity']}] {f['location']} {f['reason']}" for f in found["findings"][:5])
        convergence.handoff_or_stop(repo, store, store.get(), kind="review", stage="build", why=why, stop="review")
        return None
    if refused >= cap():
        detail = f"백엔드 리뷰가 {refused}번 거부했다 — " + \
            " / ".join(f"[{f['severity']}] {f['location']} {f['reason']}" for f in found["findings"][:5])
        with oneshot._lock:   # one write: the stop names the HEAD it refused at the cap (`capped`), so a server
            # dying in between never leaves a refusal behind a `restart`, and a later cap change moves nothing
            store.put(reviews=reviews, refused=refused, **counters, working=None, later=later_of(o, found), stopped={
                "reason": "review", "detail": detail, "state": store.get()[store.state], "capped": found["head"]})
        return None
    # `working` names the build before it is sent: a server that dies in between leaves it for `recover`.
    return to_build(repo, o, reviews, found, refused=refused, **counters)


def to_build(repo: str, o: dict, reviews: list[dict], found: dict, **fields):
    """The refusal's build turn, sent once the tree is free, in one write with `fields`. An area refused `STUCK`
    rounds gets its mechanism replaced in this turn; once a build passes, a later refusal of it goes to the owner."""

    spec = oneshot_spec.saved(repo, oneshot={"stage": "build", "reviews": reviews, "attempts": 0, "working": "build",
                                             "fix": "review", "later": later_of(o, found), **fields})
    text = oneshot_answers.composed(fixing(spec, found), replacing(repo, spec["oneshot"], found))
    # Only this first dispatch carries the exception. A retry gets a new composed prompt.
    text.first_review_repair = _first_repair(o, fields.get("refused"))

    def repair():
        if oneshot_build.owner().upgrade_review(spec):
            return True  # the design worker has reserved the tree
        return oneshot_build.send(repo, "build", text)

    return repair


def replacing(repo: str, o: dict, found: dict) -> dict:
    """The areas the build turn for `found`, the last of `o`'s reviews, is told to replace, on either path (under
    the cap, or `[재개]` after it), replaced once a build passes; returned: the refusal that turn's text carries."""

    sent = blocking_indices(o, found)
    serious = [found["findings"][i] for i in sent]
    new = stuck_areas((o.get("reviews") or [])[:-1], serious, o.get("replaced") or [])
    if new != (o.get("replacing") or []):
        oneshot_spec.saved(repo, oneshot={"replacing": new or None})
    return {"head": found["head"], "areas": sorted({area_of(f) for f in serious}), "sent": sent}


def later_of(o: dict, found: dict) -> list[dict]:
    """The work left to a kind's own later build: what earlier verdicts left there, and this one's findings that
    carry `later`, each once; that build's turn reads them all."""

    out = list(o.get("later") or [])
    for f in found["findings"]:
        item = {"kind": f["later"]["kind"], "what": f["later"]["what"], "location": f["location"], "reason": f["reason"]} \
            if "later" in f else None
        if item and item not in out:
            out.append(item)
    return out


def later_text(o: dict, kinds: list[str] | None = None) -> str:
    """The work the backend review left to these kinds' builds, appended to that build's turn."""

    items = [x for x in o.get("later") or [] if kinds is None or x["kind"] in kinds]
    if not items:
        return ""
    return ("\n\n## Left to this build by the backend review\n\nThe backend review found that these belong to a "
            "kind's own build rather than the core. Build each one, and say in your answer where:\n\n"
            + "\n".join(f"- ({x['kind']}, `{x['location']}`) {x['what']} — {x['reason']}" for x in items) + "\n")


def _file_of(location: str | None) -> str:
    return str(location or "").split(":", 1)[0].strip()


def _last_passed_measure_ts(o: dict) -> float:
    from .oneshot_measure_episodes import failed_metrics
    return max(
        (float(m.get("ts") or 0) for m in (o.get("measures") or [])
         if not m.get("manual") and m.get("status") in ("passed", "owner")
         and not m.get("violations") and not failed_metrics(m)),
        default=0.0,
    )


def _repeated_heuristic(o: dict, finding: dict) -> bool:
    """Escalate a repeated speculative restriction for a decision, never silently approve it."""
    def speculative(f):
        basis = str(f.get("blocking_basis") or "").casefold()
        if _hard_blocker(f):
            return False
        text = f"{basis} {f.get('area')} {f.get('reason')}".casefold()
        return any(k in text for k in ("heuristic", "hypothetical", "speculative", "punctuation",
                                       "휴리스틱", "가상 반례", "구두점", "이론적"))

    if o.get("review_head") or not speculative(finding) or not measured(o, o.get("built_head")):
        return False
    path = _file_of(finding.get("location"))
    for review in reversed(o.get("reviews") or []):
        if review.get("verdict") != "refuse":
            break
        for prev in blocking(review, o):
            if speculative(prev) and (area_of(prev) == area_of(finding)
                                      or path and _file_of(prev.get("location")) == path):
                return True
    return False


def conflicted(o: dict, found: dict) -> list[dict]:
    """The areas of this refusal needing arbitration or an owner decision: one refused again after the build
    replaced its mechanism once, one the builder answered in two rounds with a requirement a change would break,
    one still refused repeatedly after a prior ruling (oscillation), or a single hotspot file refused across
    4+ prior rounds in the current post-measurement cycle under rotating area labels."""

    replaced, answers, rulings = set(o.get("replaced") or []), o.get("answers") or [], o.get("rulings") or {}
    reviews = o.get("reviews") or []
    past = refusals(reviews)
    cutoff = _last_passed_measure_ts(o)
    cycle_rounds = {
        n for n, r in enumerate(reviews, 1)
        if r.get("verdict") == "refuse" and (cutoff <= 0 or float(r.get("ts") or 0) >= cutoff)
    }
    out: list[dict] = []
    unresolved = blocking(found, o)
    can_escalate_heuristic = not any(_hard_blocker(f) for f in unresolved)
    for f in unresolved:
        a = area_of(f)
        if not a or any(c["key"] == a for c in out):
            continue
        why = ""
        if a in rulings:
            ruling = rulings[a]
            if ruling.get("keep") == "build":
                continue
            since = int(ruling.get("round") or 0)
            after_rounds = {x["round"] for x in past if area_of(x) == a and x["round"] > since}
            if len(after_rounds) >= 1:  # this refusal is the 2nd refusal after the ruling -> stalled/recurred
                why = "replaced" if ruling.get("by") == "arbiter" else "stalled"
            else:
                continue
        else:
            rounds = {x["round"] for x in answers if area_of(x) == a and x.get("breaks")}
            loc_file = _file_of(f.get("location"))
            file_rounds = {
                x["round"] for x in past
                if x["round"] in cycle_rounds and loc_file and _file_of(x.get("location")) == loc_file
            }
            why = ("replaced" if a in replaced else "answered" if len(rounds) >= 2
                   else "stalled" if len(file_rounds) >= 4 or (can_escalate_heuristic and _repeated_heuristic(o, f)) else "")
        if why:
            out.append({"key": a, "area": f["area"], "why": why,
                        "findings": [{k: g[k] for k in ("location", "severity", "reason", "evidence", "breaks",
                                                        "blocking_basis", "recall_risk") if k in g}
                                     for g in unresolved if area_of(g) == a],
                        "answers": [x for x in answers if area_of(x) == a][-3:]})
    return out


def stuck_areas(past_reviews: list[dict], serious: list[dict], replaced) -> list[str]:
    """The areas of `serious` refused `STUCK` rounds or more, this one included, whose mechanism the build has
    not replaced yet. Each is replaced once; one refused after that goes to the owner (`conflicted`)."""

    areas = {area_of(f) for f in serious} - {""} - set(replaced)
    past = [f for f in refusals(past_reviews) if area_of(f) in areas]
    rounds = {a: 1 + len({f["round"] for f in past if area_of(f) == a}) for a in areas}
    return sorted(a for a, n in rounds.items() if n >= STUCK)


def verdict(store, spec: dict, tree: Path) -> dict | None:
    """The checked verdict on the frozen HEAD, or `None` after stopping."""

    try:
        with seen_at(spec, store) as seen:   # the reviewer reads its own checkout of the approved HEAD
            rules = ruled(spec, tree, head_of(spec))
            head, how, added = frozen(spec, seen, rules)
            found = oneshot.turned(store, "review", oneshot.prompt("review", shape(spec["oneshot"])),
                                   review_text(spec, head, how, rules), "oneshot-review",
                                   lambda value: verdict_of(value, head, deferrable(spec),
                                                            {**rules, "spec": spec, "seen": seen,
                                                             "contract": oneshot_slice.reading(spec)["contract"]}), seen)
    except MovedError as exc:   # the approved HEAD is no longer the tree: the build checks it again
        rebuild(spec["repo"], store, f"리뷰 직전에 작업트리가 바뀌었다 — {exc}")
        return None
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
        store.stop("review", str(exc))
        return None
    return None if found is None else {**found, **({"added": added} if added is not None else {}),
                                       "focus": "narrow" if rules["changed"] is not None else "full"}


def rebuild(repo: str, store, why: str, build: str = "build") -> None:
    """The tree is not what the build passed: `[재개]` sends the `build` stage's turn, whose checks run again."""

    oneshot_spec.saved(repo, oneshot={"stage": build, "attempts": 0})
    store.stop("gate", f"{why} — [재개] 로 빌드 검사부터 다시 한다")


def fixing(spec: dict, found: dict) -> str:
    from . import oneshot_pins
    o = spec["oneshot"]
    # Those waiting for a device or a later build, and those the owner ruled for the builder, ask nothing now.
    serious = blocking(found, o)
    unlocked = sorted(oneshot_pins.review_cited_unit_tests(o, active_only=True))
    unit_note = (
        "The blocking review cites non-planned unit test file(s) relying on the defective behavior; "
        "you may update only those file(s) to match the fixed contract without deleting them "
        "(all planned contract tests remain frozen): " + ", ".join(f"`{p}`" for p in unlocked) + ". "
    ) if unlocked else ""
    return (f"An independent read-only review refused HEAD `{found['head']}`. Fix every finding below "
            "where it points, without changing the pinned contract tests. " + unit_note
            + "Reproduce the counterexample first. "
            "Exercise the real changed path with different inputs after the fix. Keep a small general regression "
            "for a logic error. Never encode the example, required answer, or target score in production. "
            "A finding you disagree with gets an "
            "entry in your `oneshot-answers` block instead of a change, naming the test you commit to pin the "
            "behaviour you defend. Either way this turn ends on a new commit: a HEAD the review already refused "
            "is never read again.\n\n```json\n"
            f"{json.dumps(serious, ensure_ascii=False, indent=2)}\n```\n\n"
            + rulings_text(o) + recurring(o.get("reviews") or [], found, serious, o.get("replaced") or [])
            + oneshot_build.build_text(spec))


def recurring(reviews: list[dict], found: dict, serious: list[dict], replaced=()) -> str:
    """The earlier refusals in the areas this one names; an area refused `STUCK` times or more, and not yet
    replaced (`replaced`), gets its mechanism replaced by the same build turn, once."""

    areas = {area_of(f) for f in serious} - {""}
    past = [f for f in refusals(reviews[:-1]) if area_of(f) in areas]   # the last review is `found` itself
    if not past:
        return ""
    rounds = {a: 1 + len({f["round"] for f in past if area_of(f) == a}) for a in areas}
    stuck = sorted(a for a, n in rounds.items() if n >= STUCK and a not in set(replaced))
    def identity(f):
        return area_of(f), f.get("location"), f.get("severity"), f.get("reason")

    # Count the original rounds above, but print an identical finding only once.
    seen = {identity(f) for f in serious}
    unique = []
    for f in reversed(past):
        if identity(f) not in seen:
            unique.append(f)
            seen.add(identity(f))
    said = ("Earlier refusals in the same areas (duplicates omitted):\n\n```json\n"
            f"{json.dumps(unique[::-1], ensure_ascii=False, separators=(',', ':'))}\n```\n\n")
    if stuck:
        said += ("The review has refused " + ", ".join(f"`{a}` {rounds[a]} times" for a in stuck) + ": each fix of one "
                 "case has led to the next. Do not add one more special case. Read that area's findings together, "
                 "name the assumption they share, and replace the mechanism with one that meets the requirements "
                 "without it, removing the special cases the old one gathered; then check every finding of the "
                 "area, earlier ones included, against the new mechanism. Say in your answer what you replaced "
                 "and why.\n\n")
    return said


def _resolve_pending_ref(o: dict) -> tuple[dict | None, list[int]]:
    pending = o.get("pending_review_findings") or {}
    head = pending.get("head")
    indices = pending.get("indices") or []
    if not head or not indices:
        return None, []
    ref = next((r for r in reversed(o.get("reviews") or []) if r.get("verdict") == "refuse" and r.get("head") == head), None)
    if not ref:
        return None, []
    findings = ref.get("findings") or []
    sent = [i for i in indices if 0 <= i < len(findings) and not ruled_out(o, findings[i])]
    return ref, sent


def _pending_review_turn(spec: dict, o: dict) -> str | None:
    ref, sent = _resolve_pending_ref(o)
    if not ref or not sent:
        return None
    scoped_ref = {**ref, "findings": [ref["findings"][i] for i in sent]}
    serious = blocking(scoped_ref, o)
    new = stuck_areas((o.get("reviews") or [])[:-1], serious, o.get("replaced") or [])
    if new != (o.get("replacing") or []):
        oneshot_spec.saved(spec["repo"], oneshot={"replacing": new or None})
    refusal = {"head": ref["head"], "areas": sorted({area_of(f) for f in serious}), "sent": sent}
    return oneshot_answers.composed(fixing(spec, scoped_ref), refusal)


def build_turn(spec: dict) -> str:
    """A resumed build's turn: what sent the build back, again, while it stands: the real measurement's failure
    (`oneshot_measure.fixing`) or the review's refusal of the built HEAD."""

    o = spec["oneshot"]
    if o.get("fix") in ("measure", "plan", "moved"):
        from . import oneshot_measure   # it imports this module
        if text := oneshot_measure.fixing(spec):
            return text
    # Only a build the review sent back resends it; one saved before `fix` was kept is a plain build (owner).
    if o.get("fix") != "review":
        return oneshot_build.build_text(spec)
    if pending := _pending_review_turn(spec, o):
        return pending
    if last := standing(o):
        return oneshot_answers.composed(fixing(spec, last), replacing(spec["repo"], o, last))
    return oneshot_build.build_text(spec)


def standing(o: dict) -> dict | None:
    """The last review, while it is a refusal of the built HEAD."""

    last = (o.get("reviews") or [None])[-1]
    return last if last and last["verdict"] == "refuse" and last["head"] == (o.get("review_head") or o.get("built_head")) else None


def capped(o: dict) -> bool:
    """Stopped at the cap with the built HEAD refused: `[재개]` repairs it, a second reading would only repeat.
    Read off the stop itself, never today's cap: any other stop of the review reads the HEAD again."""

    last = standing(o)
    return last is not None and (o.get("stopped") or {}).get("capped") == last["head"]


def resume(repo: str) -> None:
    """`[재개]` in `review`, the built HEAD not refused at the cap: the review run again on the current HEAD."""

    oneshot_spec.saved(repo, oneshot={"refused": 0})
    begin(repo)


def limits(spec: dict) -> dict:
    """What the screen counts a stage's tries against: the server's own caps, never a copy on the screen."""

    from . import oneshot_critique   # it imports this module

    return {"limits": {"attempts": oneshot_build.MAX_ATTEMPTS, "refusals": cap(),
                       "critiques": oneshot_critique.MAX_ROUNDS}}


def _rrsi_telemetry_view(spec: dict) -> dict:
    from . import oneshot_rrsi
    active = oneshot_slice.current(spec)
    reading = oneshot_slice.view(spec, active["id"]) if active else spec["oneshot"]
    return {
        "rrsi_telemetry": oneshot_rrsi.telemetry(reading),
        "last_defect_brief": reading.get("last_defect_brief"),
    }


oneshot_spec.VIEWS.append(limits)
oneshot_spec.VIEWS.append(lambda spec: {"fake_review": oneshot_fake.view_of(spec)})
oneshot_spec.VIEWS.append(_rrsi_telemetry_view)


class Rulings(BaseModel):
    rulings: dict[str, dict]   # by conflict `key`: `keep` (`review`, `build`, `owner`) and the owner's `note`
    head: str = ""   # the refused HEAD the owner saw the board for; any other is refused with 409


@router.post("/api/oneshot/spec/{repo}/conflict")
def rule(repo: str, body: Rulings) -> dict:
    """The owner settles each area the builder and the review could not both meet. A ruling for the builder
    leaves nothing to fix there and the review may no longer refuse it; one for the review, or the owner's own
    words, goes to the build. When nothing is left to fix, the same HEAD is reviewed again under the rulings.
    A sliced record's board is its active slice's, so the request runs in that slice's lane."""

    with oneshot_spec.lane_of(oneshot_spec.raw(repo)):
        return _rule(repo, body)


@router.post("/api/oneshot/spec/{repo}/conflict/arbitrate")
def rearbitrate(repo: str) -> dict:
    """Re-run the autonomous RRSI-aware conflict arbiter on an idle conflict board without manual side-picking."""
    from . import oneshot_arbiter
    with oneshot_spec.lane_of(oneshot_spec.raw(repo)):
        return oneshot_arbiter.retry(repo)


def _rule(repo: str, body: Rulings) -> dict:
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        oneshot_spec.idle(o, "conflict")
        reviews, conflicts = o.get("reviews") or [], o.get("conflicts") or []
        if not reviews or body.head != reviews[-1]["head"]:
            raise HTTPException(409, "보드가 그 사이 바뀌었다 — 다시 불러와 새 보드에서 정하라")
        rulings = dict(o.get("rulings") or {})
        for c in conflicts:
            got = body.rulings.get(c["key"]) or {}
            keep, note = got.get("keep"), str(got.get("note") or "").strip()
            if keep not in KEEPS:
                raise HTTPException(400, f"`{c['area']}` 를 아직 정하지 않았다 — 셋 중 하나를 고른다")
            if keep == "owner" and not note:
                raise HTTPException(400, f"`{c['area']}` 를 직접 정하려면 어떻게 할지 적는다")
            if len(note) > MAX_NOTE:
                raise HTTPException(400, f"`{c['area']}` 의 글은 {MAX_NOTE}자까지다")
            rulings[c["key"]] = {"area": c["area"], "keep": keep, "note": note, "round": len(reviews), "by": "owner"}
        # One write: the rulings, the cleared board and the next stage, so no stop in between leaves an empty board.
        o, last = {**o, "rulings": rulings}, reviews[-1]
        left = blocking(last, o)
        if left:
            then = to_build(repo, o, reviews, last, rulings=rulings, conflicts=None)
        else:   # every finding ruled for the builder: the rulings are new input, so the same HEAD is read again
            oneshot_spec.saved(repo, oneshot={"rulings": rulings, "conflicts": None, "stage": "review", "attempts": 0,
                                              "working": "review"})
            then = lambda: begin(repo)   # noqa: E731
    then()
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


oneshot_spec.SHEETS.add("conflict")
oneshot_spec.WAITS.add("conflict")
