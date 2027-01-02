"""handoff — what an implementer reads before anything else, and what it hands back instead of redesigning.

A spec's JSON gave a write session the goal, the done items and the grounds, all at the same weight. A
repository whose documents carry designs from different stages (`docs/design/backend.md` describing a capture
pipeline the app no longer starts, `.wiki/project.md` the in-app reader that replaced it) then left a light
implementer to pick the stronger-looking one, and it reshaped the old pipeline. Three fields settle that up
front, written by the model that wrote the spec: `task` (the single job and its kind), `precedence` (which
document, or which lines of it, govern and which are legacy or background) and `escalate` (when to stop and
hand back). `text` puts them at the very top of the write session's prompt.

When the implementer hits a stop condition it ends its answer with an `escalation` block. The server sends
the conflict to the current spec model in a read-only turn, which keeps the spec with guidance or revises it.
Work that has to land first is an earlier done item of a revision, in this task's own branch: a prerequisite
task split off mid-way left the task it held waiting for good (realtime-screen-translator, revision 7's
`reopen-kept-chapter-fast`). No count of answers hands the task to the person. An unavailable spec model
or an answer that cannot be applied does. The implementer's own `spec-update` may not move the goal or the scope
(`narrowed`).
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from pathlib import Path

import requirement_fidelity as fidelity
from common import errorlog

from . import oneshot_proposal_arbiter as arbiter
from . import channels, omm_header, oneshot_preflight, query

KINDS = ("fix", "change", "feature", "refactor", "docs")
ROLES = {"current": "the contract for this task",
         "legacy": "an earlier design: context only; do not change what it describes unless the task says so",
         "reference": "background only, never a contract"}
# Always in force; a spec adds only what is particular to its task.
DEFAULT_ESCALATE = (
    "The code contradicts the spec or a `current` document.",
    "Meeting the task needs an architecture change the spec does not describe: a new component, a moved "
    "boundary, a changed data model, transaction boundary or public interface.",
    "The task requires changing code that only a `legacy` document describes.",
    "A done item cannot be met as the spec states it.",
)
TOOLS = "Read,Glob,Grep"   # the author reads the worktree; it never writes there
RANGE = re.compile(r"^(.+?):(\d+)[-–](\d+)$")
ANSWERS = ("spec-update", "guidance")
PROMPT = (Path(__file__).resolve().parents[2] / "tool/prompts/escalation.md").read_text(encoding="utf-8")
NARROWED = ("Your `spec-update` changed the {what}. That is the spec author's decision, not the implementer's: "
            "the update was not applied. If the code or the documents make the spec impossible as written, end "
            "your answer with an `escalation` block as your instructions describe; otherwise carry on under "
            "revision {rev}.")


def lines(path: Path) -> int:
    with path.open(encoding="utf-8", errors="replace") as f:
        return sum(1 for _ in f)


def checked(repo: Path, block: dict, strict: bool = True, kept: list | tuple = ()) -> dict:
    """`task`, `precedence` and `escalate` of a spec block, validated against `repo`; `ValueError` names
    what is wrong. A reference names an existing file or folder inside the repository, a range lines that
    file has; not `strict`, only a reference inside the repository (one checked in another checkout). An
    entry of `kept`, the spec's standing ones, was checked when it came in: a file that changed under it
    since never blocks a revision of something else."""

    task = block.get("task")
    if not isinstance(task, dict) or task.get("kind") not in KINDS or not isinstance(task.get("what"), str) \
            or not task["what"].strip():
        raise ValueError(f"`task` 는 {{\"kind\": {'|'.join(KINDS)}, \"what\": 한 문장}} 이어야 한다")
    given = block.get("precedence")
    if not isinstance(given, list) or not given:
        raise ValueError("`precedence` 는 이 작업에 적용할 문서를 우선순위대로 담은 비지 않은 목록이어야 한다")
    # Standing means the same reference with the same authority: one promoted to `current` is checked again.
    root, ranked, standing = repo.resolve(), [], {(p.get("ref"), p.get("role")) for p in kept if isinstance(p, dict)}
    for p in given:
        if not isinstance(p, dict) or not isinstance(p.get("ref"), str) or not isinstance(p.get("role"), str) \
                or p["role"] not in ROLES:
            raise ValueError(f"`precedence` 항목마다 `ref` 와 `role`({'|'.join(ROLES)}) 이 있어야 한다")
        ref = p["ref"].strip()
        m = RANGE.match(ref)
        target = (root / (m.group(1) if m else ref)).resolve()
        if target != root and root not in target.parents:
            raise ValueError(f"`precedence` 의 `{ref}` 는 저장소 밖이다")
        fresh = strict and (ref, p["role"]) not in standing
        if fresh and not target.exists():
            raise ValueError(f"`precedence` 의 `{ref}` 가 저장소에 없다")
        if fresh and m:
            first, last = int(m.group(2)), int(m.group(3))
            if not target.is_file() or not 1 <= first <= last <= lines(target):
                raise ValueError(f"`precedence` 의 `{ref}` 줄 범위가 파일에 없다")
        ranked.append({"ref": ref, "role": p["role"], **({"why": " ".join(p["why"].split())}
                                                        if isinstance(p.get("why"), str) and p["why"].strip() else {})})
    escalate = block.get("escalate") or []
    if not isinstance(escalate, list) or not all(isinstance(e, str) for e in escalate):
        raise ValueError("`escalate` 는 글줄의 목록이어야 한다")
    return {"task": {"kind": task["kind"], "what": " ".join(task["what"].split())}, "precedence": ranked,
            "escalate": [e.strip() for e in escalate if e.strip() and e.strip() not in DEFAULT_ESCALATE]}


FIELDS = frozenset({"task", "precedence", "escalate"})


def given(block: dict) -> bool:
    return any(k in block for k in FIELDS)


def followed(spec: dict, change: dict) -> dict:
    """A rewritten goal without a task of its own carries the task with it: the old task would stay the first
    thing the implementer reads (the draft editor has no task field)."""

    goal = " ".join(str(change.get("goal") or "").split())
    if not spec.get("task") or "task" in change or not goal or goal == spec.get("goal"):
        return {}
    return {"task": {**spec["task"], "what": goal}}


def surveyed(s: dict) -> dict:
    """A refactoring survey card's fields: the survey's evidence is the card's contract. Its paths were
    checked in the survey's own checkout, which may stand on another commit (`checked`, not `strict`)."""

    return {"task": {"kind": "refactor", "what": f"{s['title']}. {s['change']}"},
            "precedence": [{"ref": p, "role": "current", "why": "survey evidence for this pipeline"}
                           for p in sorted({e["path"] for e in s["evidence"]})]}


def text(path: Path, spec: dict) -> str:
    """The section a write session reads first; empty for a spec from before these fields."""

    if not spec.get("task"):
        return ""
    from . import oneshot_slice

    row = oneshot_slice.by_tree(spec, path)
    conditions = DEFAULT_ESCALATE
    if (row or spec.get("oneshot") or {}).get("revision"):
        # A draft that does not implement the new design is the reason for this revision.
        conditions = ("The current requirements or approved documents contradict each other. Differences "
                      "between the draft and the requested design are implementation work. In tests, pin "
                      "the expected behaviour even when the draft fails it. Submit the runner for red "
                      "assertions. Repair only retired integrations and server-authorized offline failures "
                      "before build.", *DEFAULT_ESCALATE[1:])
    out = ["## Read this first", "", f"**Task ({spec['task']['kind']}):** {spec['task']['what']}",
           "**Done when:** every `done` item of the spec below holds. Do this one task; anything else is out.",
           "", "**Which documents govern this task, in order.** When two disagree, the earlier one wins.", ""]
    for n, p in enumerate(spec.get("precedence") or [], 1):
        m = RANGE.match(p["ref"])
        target = path / (m.group(1) if m else p["ref"])
        try:
            size = "folder" if target.is_dir() else f"{lines(target)} lines"
        except OSError:
            size = "missing in this checkout"
        where = f"`{m.group(1)}` lines {m.group(2)}–{m.group(3)} ({size})" if m else f"`{p['ref']}` ({size})"
        out.append(f"{n}. {where} — **{p['role']}**: {ROLES[p['role']]}." + (f" {p['why']}" if p.get("why") else ""))
    out += ["", "A document you loaded only partway is not read: before relying on a `current` document, read "
            "all of it, or all of the lines named above. A document not listed never outranks one that is; "
            "where it disagrees with a listed one, escalate.", "",
            "**Stop and hand back, do not redesign, when:**", "",
            *[f"- {e}" for e in [*conditions, *spec.get("escalate", [])]], "",
            "To hand back, end the answer with an `escalation` block as the rules below describe, and leave "
            "what the conflict touches unchanged.", "", ""]
    return "\n".join(out)


def brief(spec: dict) -> dict:
    """The fields as the spec JSON a reviewer reads carries them."""
    return {k: spec[k] for k in ("task", "precedence", "escalate") if spec.get(k) is not None}


# -- The implementer's own revision --------------------------------------------------------------------

def narrowed(spec: dict, change, person: bool) -> str:
    """Why an implementer's `spec-update` is not applied, or "" when it may be. A person's own turn may move
    anything; a server-sent one may reword `done` and carry a person's scope decision into `out` (a review
    repair does), but never move the goal or these fields."""

    if person or not isinstance(change, dict):
        return ""
    moved = [k for k in ("goal",) if k in change and " ".join(str(change[k]).split()) != spec.get("goal")]
    moved += [f"`{k}`" for k in sorted(FIELDS) if k in change]
    return NARROWED.format(what=" and ".join(moved), rev=spec["rev"]) if moved else ""


def held_back(path: Path, run, spec: dict, change):
    """`specs._check`'s step for a `spec-update` `narrowed` refuses: `None` when it may be applied; else
    the turn telling the implementer to escalate instead, once, and after a second try a stop."""

    from . import loop, specs
    if not (why := narrowed(spec, change, getattr(run, "person", False))):
        return None
    if loop.LOOPING.fullmatch(spec["state"]):
        # The review loop sends this repair's retries: a second sender would race it for the worktree.
        why = f"리뷰 수정 턴이 목표·작업 지시를 바꾸려 했다 — 반영하지 않았다. 사람이 판단한다:\n{json.dumps(change, ensure_ascii=False)[:6000]}"
        loop.asked(spec["repo"], spec["id"], why)
        specs.failed(run, spec, why)
        return lambda: None
    if spec.get("narrow_asked"):
        specs.update(spec["repo"], spec["id"], narrow_asked=False)
        specs.failed(run, spec, "구현 모델이 목표·작업 지시를 다시 바꾸려 했다 — 상위 판단이 필요하다")
        return lambda: None
    specs.update(spec["repo"], spec["id"], narrow_asked=True)
    specs.note(run, "구현 모델의 명세 변경이 목표·작업 지시를 건드려 반영하지 않았다 — 상위 모델로 넘기라고 알린다")
    return lambda: None if run.halt.is_set() else specs.again(path, run.chat, why, spec)


# -- Escalation -----------------------------------------------------------------------------------------

def shaped(value) -> bool:
    return isinstance(value, dict) and all(isinstance(value.get(k), str) and value[k].strip()
                                           for k in ("conflict", "question")) \
        and isinstance(value.get("where"), list) and bool(value["where"]) \
        and all(isinstance(w, str) and w.strip() for w in value["where"])


def found(blocks: list[dict]) -> list[dict]:
    return [b for b in blocks if b["name"] == "escalation"]


def author_of(spec: dict) -> dict:
    """Who wrote the spec. An unfinished oneshot whose design was approved (`design_head`) before the approval
    kept it asks the design's author, else the spec model the run pinned at its start by name. A CLI default
    names no model that wrote it: the person decides, as for a card with no author. A oneshot whose owner switched
    the spec model while stopped keeps that route, pointed at the spec model now in place, its default included
    (plan 21a): the author it recorded may be gone. A task with no route still goes to the person."""

    o = spec.get("oneshot") or {}
    if not (switched := o.get("spec_switched")):
        return written(spec)
    # The switch rewrote the fields the route is read from: the route as it was then (`routed`), or an author
    # recorded since (a design approved after the switch). `True`, saved by an earlier build, recorded no route.
    if (isinstance(switched, dict) and switched.get("routed")) or spec.get("author") \
            or (spec.get("source") or {}).get("author"):
        return (o.get("models") or {}).get("spec") or {"model": "", "effort": ""}
    return {}


def assigned(spec: dict, *, validate=True) -> tuple[dict, str] | None:
    """Resolve a new handoff or inherited research turn without changing authorship.

    Only an explicit project pick supersedes a regular card's author. The conversation's implicit
    default (including the fallback for a delisted model) must never redirect a handoff.
    """
    if (spec.get("source") or {}).get("focus") == "next" and not (
            spec.get("oneshot") or spec.get("refactor") or spec.get("planning")):
        try:
            saved = query.chosen(spec["repo"], strict=True)
            if "next" in saved:
                role = channels.Role.model_validate(saved["next"])
                if validate:
                    query.requested(role.model, role.effort)
                return role.model_dump(), "project_settings"
        except Exception as exc:  # an unreadable or unavailable selection must not spend the old model's quota
            errorlog.record("handoff.assigned", exc)
            return {}, "project_settings"
    if author := author_of(spec):
        return author, "spec_author"
    return None


def configured(spec: dict) -> dict:
    """A task card older than the author's record: the spec model the project's settings pick now answers.
    The person had no cell to answer in, only the card's fault (video-translate-overlay-2
    playlist-recommendations, 2026-12-02). A oneshot keeps its own routes (`author_of`)."""

    if spec.get("oneshot"):
        return {}
    focus = (spec.get("source") or {}).get("focus")   # an adopted PR's "pr" or a release repair's is no channel
    try:
        cfg = query.config(focus if focus in channels.BY_ID else "next", spec["repo"])
    except Exception as exc:  # noqa: BLE001 — the Codex list or a malformed saved pick: the person, as before
        errorlog.record("handoff.configured", exc)
        return {}
    model = (cfg.get("model") or "").strip()
    return {"model": model, "effort": cfg.get("effort") or ""} if model else {}


def written(spec: dict) -> dict:
    if got := spec.get("author") or (spec.get("source") or {}).get("author"):
        return got
    o = spec.get("oneshot") or {}
    if o.get("stage") in (None, "done") or not o.get("design_head"):
        return {}
    pinned = o.get("design_author") or (o.get("models") or {}).get("spec") or {}
    return pinned if pinned.get("model") else {}


def _cited_excerpts(worktree: Path, where: list) -> str:
    """Bounded read-only excerpts of `escalation["where"]` lines so the spec model starts with exact evidence."""
    from agent import read_tools
    if not where or not worktree.is_dir():
        return ""
    root = worktree.resolve()
    parts: list[str] = []
    budget = 6_000
    seen: set[tuple[str, int, int]] = set()
    for raw in where[:8]:
        if not isinstance(raw, str) or budget <= 200:
            break
        m = re.match(r"^([^:\r\n]+?)(?::(\d+)(?:-(\d+))?)?$", raw.strip())
        if not m:
            continue
        rel, start_s, end_s = m.group(1).replace("\\", "/").lstrip("./"), m.group(2), m.group(3)
        if not rel or ".." in Path(rel).parts or read_tools.private(Path(rel)):
            continue
        target = (root / rel).resolve()
        if root not in target.parents or not target.is_file():
            continue
        try:
            lines = target.read_bytes().decode("utf-8", "replace").splitlines()
        except OSError:
            continue
        if not lines:
            continue
        start = max(1, (int(start_s) - 3) if start_s else 1)
        end = min(len(lines), (int(end_s) + 3) if end_s else (int(start_s) + 12 if start_s else 40))
        if end - start + 1 > 60:
            end = start + 59
        key = (rel, start, end)
        if key in seen:
            continue
        seen.add(key)
        chunk = f"### {rel}:{start}-{end}\n" + "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, end + 1))
        if len(chunk) > budget:
            chunk = chunk[:budget] + "\n...(truncated)"
        parts.append(chunk)
        budget -= len(chunk)
    if not parts:
        return ""
    return ("\n\nCited excerpts (read only additional files directly needed to settle this specific conflict "
            "instead of scanning the entire repository):\n\n" + "\n\n".join(parts))


def current_escalation(o: dict, entry: dict) -> bool:
    from . import oneshot_exclusions

    sid = o.get("active_slice")
    return (entry.get("slice") == sid if sid else not o.get("slices")) and oneshot_exclusions.current(o, entry)


def question(spec: dict, escalation: dict, *, hide=None) -> str:
    """The author's turn: the spec as the implementer has it, and what it ran into."""

    from . import specs
    instructions = ""
    if (spec.get("oneshot") or {}).get("stage") not in (None, "done"):
        from common import masked
        from . import oneshot_convergence, oneshot_exclusions as exclusions, oneshot_review, oneshot_slice
        instructions = " This is an unfinished oneshot. Read only the relevant approved contract section under docs/design."
        instructions += "\n" + exclusions.prompt(spec["oneshot"])
        instructions += oneshot_convergence.context(spec)
        instructions += oneshot_slice.dependency_context(spec)
        if rulings := oneshot_review.rulings_text(oneshot_slice.reading(spec)):
            instructions += masked(rulings, hide)
            instructions += (
                "Compare the cited assertions with the applicable ruling. A passing preflight describes the "
                "current candidate and cannot by itself resolve a conflict. During review repair, propose a "
                "`spec-update` with scope `fixtures` only for a confirmed conflict eligible under the existing "
                "review fixture rules. Identify the exact editable contract file and assertion. Only the tests "
                "owner may correct that fixture after authorization. Preserve all other checks and acceptance "
                "criteria. Do not repeat passed checks or weaken assertions to obtain a pass.\n")
        if (past := spec.get("escalations")) and current_escalation(spec["oneshot"], past[-1]):
            last = past[-1]
            prior = {"conflict": (last.get("escalation") or {}).get("conflict"),
                     "answer": last.get("answer")}
            instructions += "\nPrevious escalation and decision:\n" + json.dumps(prior, ensure_ascii=False)[:4000]
    touched = [str(w).split(":", 1)[0] for w in (escalation.get("where") or []) if isinstance(w, str)]
    omm = ("\n\n" + omm_header.summary_header(Path(spec["worktree"]), touched=touched)
           if spec.get("worktree") else "")
    excerpts = _cited_excerpts(Path(spec["worktree"]), escalation.get("where") or []) if spec.get("worktree") else ""
    return (f"The task spec, revision {spec['rev']}:\n\n{text(Path(spec['worktree']), spec)}{specs.brief(spec)}\n"
            f"The implementer stopped and handed back:\n\n```json\n{json.dumps(escalation, ensure_ascii=False, indent=2)}"
            f"\n```\n\nRead the code and documents it cites in this checkout, then answer with exactly one of "
            f"{', '.join(f'`{a}`' for a in ANSWERS)} as your instructions describe.{instructions}{excerpts}{omm}")


def ask(path: Path, author: dict, system: str, text_: str, run, read_roots=(), *, hold_answer=False) -> str:
    """One read-only turn of `author` in `path`; its final answer. Patched in tests.

    Whatever stops the work turn — its Stop, the review loop's, a worktree removal, the server — sets the
    run's halt, and the author's turn ends with it: the worktree is held until this returns."""

    from .agent_session import ChatSession
    chat = ChatSession(path, tools=TOOLS, **({"read_roots": read_roots} if read_roots else {}), system=system, model=author.get("model") or "",
                       effort=author.get("effort", ""), isolated=not str(author.get("model")).startswith("codex:"))
    over = threading.Event()

    def watch():
        while not over.wait(0.1):
            if run.halt.is_set():
                chat.stop(run.halt)
                return
    threading.Thread(target=watch, daemon=True, name="author-stop").start()
    # The author's turn shows in the implementer's turn as it runs: its steps and its answer, under the
    # implementer's session (the screen drops another session's events). Before, the screen showed only the
    # handoff line and the fault, and the person could not tell what the author did (2026-12-03, owner P0).
    who = f"명세 작성 모델 `{author.get('model') or '기본 모델'}`"

    def show(kind: str, said: str) -> None:
        run.put({"kind": kind, "text": said, "meta": {}, "session_id": run.chat.id, "parent_id": run.chat.parent_id})

    # A tool line is a clipped preview (`_tool_brief`, a result's first 4,000 characters) and a CLI's failure its
    # last lines: on a turn with values to hide they show by name only (`clipped`). A command's output comes in
    # chunks (`item_id`), which `Run.put`'s whole-value mask cannot cover: those never go.
    hide = getattr(run.chat, "hide", None)
    started = time.monotonic()
    usage = {"prompt_chars": len(text_), "tool_counts": {}}
    try:
        final, failed = relay(chat.say(text_, run.halt), show, who, hide, hold_answer, usage)
    except Exception as exc:   # the CLI did not start: shown, and still the person's to settle (`escalated`)
        show("said", f"{who}의 턴이 실패했다 — {clipped(str(exc), hide, type(exc).__name__)}")
        raise
    else:
        if failed:
            show("said", f"{who}의 턴이 실패했다 — {clipped(failed, hide, 'CLI 오류')}")
    finally:
        over.set()
        if hasattr(run, "author_calls"):
            run.author_calls.append((str(author.get("model") or "").startswith("codex:"),
                                     time.monotonic() - started, usage))
        chat.close()
    if failed:
        raise RuntimeError(failed)
    return final


def relay(events, show, who: str, hide, hold_answer: bool, usage: dict) -> tuple[str, str]:
    """One author turn's events forwarded to the implementer's session, as its `(final answer, failure)`."""

    final, failed = "", ""
    for ev in events:
        meta = ev.meta or {}
        if ev.kind == "tool":
            from .oneshot_profile import count_tool
            count_tool(usage["tool_counts"], meta)
        elif ev.kind == "done":
            usage.update({k: meta[k] for k in ("tokens", "cost_usd", "cost_partial") if k in meta})
        if ev.kind == "tool" and ev.text.strip() and not meta.get("item_id"):
            show("tool", f"{who} · {clipped(ev.text, hide, str(meta.get('tool') or '도구'))}")
        elif ev.kind == "progress" and ev.text.strip():
            # Whole text, so the mask holds. As `said`: a `progress` after the implementer's answer would
            # empty that answer on the live screen.
            show("said", f"{who} · {ev.text}")
        elif ev.kind == "done":
            final = ev.text
            failed = (final or "완료된 답이 없다") if (ev.meta or {}).get("error") else ""
            if not failed and not hold_answer:
                show("said", f"{who}의 답\n\n{final}")
        elif ev.kind == "error":
            failed = ev.text
    return final, failed


def conflict_key(specs, path: Path, spec: dict, value: dict, update):
    """A conflict's identity in this revision: target, scope, heads, revision and spec model; None when the tree
    cannot be read cleanly."""

    o = spec.get("oneshot") or {}
    head = specs.sh(["git", "rev-parse", "HEAD"], path)
    if head.returncode or specs.dirty(path):
        return None
    key = [value["target"], value["scope"], head.stdout.strip(), o.get("tests_head"), o.get("design_head"),
           spec["rev"], o.get("models", {}).get("spec")]
    if value.get("scope") == "maintenance":
        key.append(update.STARTED)   # keep the checkout evidence for approved checkpoint and fixture transitions
    return key


def _is_stale_empty_preflight_rejection(entry: dict) -> bool:
    if entry.get("preflight_rejected"):
        return True
    ans = entry.get("answer") or {}
    return (ans.get("kind") == "guidance" and not entry.get("preflight")
            and "Server evidence: {}" in str((ans.get("value") or {}).get("text") or ""))


def prior_answer(past: list, value: dict, key: list, check: dict, o: dict, update):
    """The earlier answer to this same conflict when it still settles the new one, or None."""

    if value.get("scope") == "maintenance":
        cleared = max((c["ts"] for c in o.get("maintenance_confirmations") or []
                       if c["target"] == value["target"]), default=0)
        prior = next((e for e in reversed(past) if update.STARTED and e.get("ts", 0) > cleared
                      and not _is_stale_empty_preflight_rejection(e)
                      and (old := e.get("conflict_key") or [])[:2] == key[:2] and old[3:] == key[3:]
                      and e.get("answer", {}).get("kind") in ("guidance", "person")), None)
    else:
        prior = next((e for e in reversed(past) if e.get("conflict_key") == key
                      and not _is_stale_empty_preflight_rejection(e)
                      and e.get("answer", {}).get("kind") in ("guidance", "person")), None)
    if (prior and current_escalation(o, prior) and prior.get("answer", {}).get("value")
            and (not check or prior.get("preflight") == check)):
        return prior
    return None


def repeated(specs, oneshot_build, repo: Path, path: Path, run, spec: dict, past: list[dict], entry: dict,
             value: dict, check: dict, final: str, update) -> tuple:
    """`(True, the answer to send)` when this conflict repeats one already answered in this revision; else
    `(False, None)`."""

    o = spec.get("oneshot") or {}
    if o.get("stage") in (None, "done") or not isinstance(value.get("target"), str) or not value["target"].strip() \
            or value.get("scope") not in ("plan", "fixtures", "timing", "design", "maintenance"):
        return False, None
    key = conflict_key(specs, path, spec, value, update)
    if key is None:
        return False, None
    entry["conflict_key"] = key
    prior = prior_answer(past, value, key, check, o, update)
    if not prior:
        return False, None
    previous = prior["answer"]
    if check and previous["kind"] == "guidance":
        return True, oneshot_build.checked(path, run, spec, final)
    reason = previous["value"].get("text") or previous["value"].get("reason", "")
    return True, person(spec, run, [*past, {**entry, "answer": previous, "reused": prior["ts"]}],
                        f"같은 {value['target']} 충돌이 같은 개정에서 반복됐습니다. 이전 결정: {reason}")


def escalated(repo: Path, path: Path, run, spec: dict, final: str):
    """`specs._check`'s step for an answer ending in an `escalation` block: `None` when there is none (the
    check goes on), otherwise what `_check` returns — the next turn to send, or nothing after a stop."""

    from . import specs
    blocks = found(specs.blocks(final)[1])
    if not blocks:
        return None
    from . import oneshot_owner_data, oneshot_build
    if oneshot_build.owns(spec) and (getattr(run, "person", False) or oneshot_build.turn_stage(spec["oneshot"]) not in oneshot_build.STAGES):
        # Only a turn its stage's check owns goes up: a person's turn, or one at an owner gate (R1, R2 …), is
        # left as that check leaves it, so no answer starts a build turn the owner has not let in.
        return oneshot_build.checked(path, run, spec, final)
    value = blocks[0].get("value")
    if len(blocks) != 1 or "error" in blocks[0] or not shaped(value):
        return ended(spec, run, "`escalation` 블록은 conflict·where·question 을 담은 JSON 객체 하나여야 한다")
    past = spec.get("escalations") or []
    entry = {"ts": time.time(), "rev": spec["rev"], "escalation": value}
    o = spec.get("oneshot") or {}
    if sid := o.get("active_slice"):
        entry["slice"] = sid
    try:
        if files := oneshot_build.cleanup_evidence(path, spec, value):
            # Resolve only an actual, cited violation and only once per checkpoint/file set.
            cleanup = {"checkpoint": spec["oneshot"]["revision"]["checkpoint"], "files": files}
            if not any(e.get("cleanup") == cleanup and current_escalation(o, e) for e in past):
                entry["cleanup"] = cleanup
                why = ("The server confirmed a retired source in the imported draft. Its removal is already "
                       "authorized in tests, including these production/auxiliary files. Keep those edits for "
                       "build. Pin the revised tests now, even if assertions fail. Defer other implementation "
                       "gaps and the measurement plan to build.")
                return applied(repo, path, run, spec, past, entry, oneshot_preflight.guidance(why, cleanup))
        check = oneshot_build.probe(path, run, spec)
    except (OSError, ValueError, subprocess.SubprocessError):
        if run.halt.is_set():
            return stopped(spec, run, [*past, {**entry, "answer": {"kind": "stopped"}}])
        specs.note(run, "명세 변경 전 고정 검사를 실행하지 못해 빌드에서 다시 확인합니다.")
        return oneshot_build.checked(path, run, spec, final)
    if check:
        if refused := oneshot_owner_data.after_author(path, run, spec, final):
            return refused[0]
        entry["preflight"] = check
        specs.note(run, oneshot_preflight.summary(check))
        if run.halt.is_set():
            return stopped(spec, run, [*past, {**entry, "answer": {"kind": "stopped"}}])
        if why := oneshot_preflight.redirect(check, value):
            if (past and current_escalation(o, past[-1]) and past[-1].get("preflight") == check
                    and past[-1].get("escalation") == value):
                return oneshot_build.checked(path, run, spec, final)
            return applied(repo, path, run, spec, past, entry, oneshot_preflight.guidance(why, check))
    from . import update
    handled, response = repeated(specs, oneshot_build, repo, path, run, spec, past, entry, value, check, final, update)
    if handled:
        return response
    # No count of the author's answers stops the task: a cap of two per revision and four in a row kept
    # handing working tasks to the person (realtime-screen-translator).
    author, source = assigned(spec) or (configured(spec), "project_settings")
    if not (author.get("model") or "").strip():
        return person(spec, run, [*past, {**entry, "answer": {"kind": "person"}}],
                      "상위 판단 필요 — 명세 모델을 확인할 수 없습니다. 모델 설정을 확인하세요. "
                      f"구현 모델의 충돌: {value['conflict']} / "
                      f"질문: {value['question']}")

    # Run here, still holding the worktree as the gate does: the author reads the tree the implementer left,
    # and its lines land in this turn's record.
    entry.update(responder=author, responder_source=source)
    specs.note(run, f"충돌을 명세 모델 `{author['model']}` 에게 넘긴다 "
                    f"(명세 {spec['rev']}판)")
    hide = getattr(getattr(run, "chat", None), "hide", None)   # a oneshot's secrets: never saved or sent on

    from . import oneshot_switch   # a spec model switched in: its first turn carries the handoff (taken in `applied`)
    lead, took = oneshot_switch.carried(spec, "spec")
    try:
        from . import chat_attachments
        roots, note = chat_attachments.shared(spec, path)
        evidence = "\nServer contract preflight:\n" + json.dumps(check) if check else ""
        answer = ask(path, author, PROMPT + note, lead + question(spec, value, hide=hide) + evidence, run,
                     **({"hold_answer": True} if check else {}),
                     **({"read_roots": roots} if roots else {}))
    except Exception as exc:   # an unanswered round trip is the person's to settle, never a silent retry
        if refused := oneshot_owner_data.after_author(path, run, spec, final):
            return refused[0]
        if run.halt.is_set():
            return stopped(spec, run, [*past, {**entry, "answer": {"kind": "stopped"}}])
        error = clipped(str(exc), hide, type(exc).__name__)   # a CLI's failure: its stderr's last lines
        return person(spec, run, [*past, {**entry, "answer": {"kind": "failed", "error": error[:500]}}],
                      f"상위 모델 왕복이 실패했다 — {error}")
    from . import oneshot_needs

    if refused := oneshot_owner_data.after_author(path, run, spec, final):
        return refused[0]
    if hide and oneshot_needs.held_in(answer, hide):   # nothing of it is used, nor named
        return person(spec, run, [*past, {**entry, "answer": {"kind": "refused"}}],
                      "상위 모델의 답에 이 세션의 비밀 값이 있어 쓰지 않는다")
    if run.halt.is_set():   # a Stop pressed while the author answered: nothing of the answer takes effect
        return stopped(spec, run, [*past, {**entry, "answer": {"kind": "stopped", "text": answer[-2000:]}}])
    latest = specs.load(spec["repo"], spec["id"]) or spec
    result = applied(repo, path, run, oneshot_build.turn_context(latest, repo, path)[1], past, entry, answer)
    if served(specs.load(spec["repo"], spec["id"]) or spec, entry["ts"]):
        took()
    return result


def served(spec: dict, ts: float) -> bool:
    """Whether the escalation at `ts` left an applied answer on record: a switched spec model's handoff has then
    served. Refused, failed, stopped or held for the person, the next spec turn carries it again."""

    mine = [e for e in spec.get("escalations") or [] if e.get("ts") == ts]
    # Only an answer `applied` put into effect: a proposal held for the person is unchecked, so the handoff waits.
    return bool(mine) and (mine[-1].get("answer") or {}).get("kind") in ("guidance", "spec-update", "auto_applied")



def turn_for(path: Path, spec: dict, owed: dict) -> str:
    """The implementer's next turn after the author answered (`owed`, `applied`'s record), built from the spec
    as it stands: guidance holds only on the revision it answered; any later revision is sent whole."""

    from . import specs
    if owed.get("kind") == "guidance" and owed.get("rev") == spec["rev"]:
        return (f"The spec stands at revision {spec['rev']}. The spec model answered your escalation:\n\n"
                f"{owed['text'].strip()}\n\nCarry on under that answer.")
    return (f"The spec model revised it to revision {spec['rev']} in answer to your escalation. It "
            f"replaces the spec in your instructions:\n\n{text(path, spec)}{specs.brief(spec)}\n"
            "Continue the task under this revision.")


def clipped(text: str, hide: dict[str, str] | None, plain: str) -> str:
    """A text the CLI adapter clipped before anyone could mask it — a tool's preview, a CLI's last lines of stderr
    under its own diagnostic — or, on a turn with values to hide, `plain`, which names it and holds none. `masked`
    needs the whole value, and a clip can cut one anywhere in the text (PR #495 rounds 2–4). `plain` is masked
    too: a hidden value can be any text, a tool's or an exception's name as well."""
    from common import masked

    return masked(plain, hide) if hide else text


def safe(run, reason: str) -> str:
    """`reason` masked with the turn's secrets: every exit of the handoff keeps or shows it."""
    from common import masked

    return masked(reason, getattr(getattr(run, "chat", None), "hide", None))


def ended(spec: dict, run, reason: str, *, stop="block"):
    """The task stops with `reason`. An unfinished oneshot's stage stops with it, where `[재개]` picks it up,
    and its finalizer records no stop of its own over it."""

    from . import oneshot_spec, specs

    reason = safe(run, reason)
    if (spec.get("oneshot") or {}).get("stage") not in (None, "done"):
        oneshot_spec.store(spec["repo"]).stop(stop, reason)
        run.checked = True
    return specs.failed(run, spec, reason)


def stopped(spec: dict, run, history: list[dict]):
    from . import runtime, specs
    spec = specs.update(spec["repo"], spec["id"], escalations=history) or spec
    if runtime.stopping.is_set():
        return ended(spec, run, "서버 재시작으로 설계 검토가 중단됐습니다. 답은 적용하지 않았습니다.", stop="restart")
    return ended(spec, run, "사람이 멈춤 — 상위 모델의 답을 적용하지 않았다")


def person(spec: dict, run, history: list[dict], reason: str):
    """The person decides: the reason on the card, and a running review loop halted on it, the same reason
    on its pause."""

    from . import loop, specs

    if any(hold(spec, history) for hold in arbiter.OWNER_HANDLERS):
        run.checked = True
        return None
    reason = safe(run, reason)   # before the loop's pause and the stage's stop keep it
    spec = specs.update(spec["repo"], spec["id"], escalations=history) or spec
    if loop.LOOPING.fullmatch(spec["state"]):
        loop.asked(spec["repo"], spec["id"], reason)
    result = ended(spec, run, reason)
    if spec.get("oneshot") and (history[-1].get("answer") or {}).get("proposed") == "spec-update":
        from . import oneshot_proposal_edit
        oneshot_proposal_edit.schedule(spec["repo"], history[-1]["ts"])
    return result


def guidance(value) -> None:
    if not isinstance(value, dict) or not isinstance(value.get("text"), str) or not value["text"].strip():
        raise ValueError("`guidance` 는 {\"text\": ...} 여야 한다")


def prerequisite_answer(spec: dict, run, held: list, name: str, value) -> str:
    """The author's answer while a prerequisite review runs: the loop stops and the person reads the answer."""

    said = value["text"] if name == "guidance" and isinstance(value, dict) and isinstance(value.get("text"), str) \
        else json.dumps(value, ensure_ascii=False, indent=1)
    return person(spec, run, held, f"상위 모델이 `{name}` 로 답했다 — 선행 리뷰 중이라 반영하지 않고 리뷰 루프를 "
                                   f"멈췄다. 답을 보고 에이전트 칸에서 이어 가라:\n{said[:6000]}")


def guided(specs, spec: dict, owed: dict, looping: bool, history: list):
    """A guidance answer saved: one write carries the answer and, in a loop, the delivery it owes (`loop.handed`)."""

    return specs.update(spec["repo"], spec["id"], escalations=history, **(
        {"handoff_owed": {**owed, "report_at": spec.get("report_at")}} if looping else {}))


def scoped(value, word) -> None:
    """A oneshot change's scope checked: one of the stages that takes a change, with its change items."""

    if value.get("scope", "design") not in ("design", "fixtures", "timing", "plan", "maintenance"):
        raise ValueError("제안을 적용할 단계를 확인할 수 없습니다")
    if value.get("scope") in ("plan", "maintenance", "timing"):
        if not value.get("changes"):
            raise ValueError("해당 단계에 적용할 변경 항목이 없습니다")
        word(value)


def _proposal(repo, path, run, spec, past, entry, value, stuck, specs):
    """Keep proposal review separate from the implementation session that raised the conflict."""
    o = spec["oneshot"]
    author = entry.get("responder") or (assigned(spec) or ({}, ""))[0]
    verdict = arbiter.adjudicate(
        path, run, spec, entry, value, author=author.get("model"),
        excerpts=lambda: _cited_excerpts(path, (entry.get("escalation") or {}).get("where") or []),
        excluded=lambda text: stuck.exclusions.hit(stuck.exclusions.restricted(o), text),
        secret=lambda text: stuck.review_secret(run, text), watch=lambda: stuck.watch_fallback(o, query.requested))
    if not verdict:
        return None
    if verdict["decision"] == "reject_to_build":
        stuck.forbid(spec, value, verdict)
        entry = {**entry, "arbiter": verdict}
        text = oneshot_preflight.guidance(verdict["guidance_text"], entry.get("preflight") or {})
        return (applied(repo, path, run, spec, past, entry, text),)
    if verdict["decision"] in arbiter.AUTO:
        selected, deferred = arbiter.approved(value, verdict)
        if deferred:
            specs.note(run, "다음 단계로 미룬 변경 · " + ", ".join(deferred))
        return (stuck.apply_auto(spec, path, run, entry, selected, verdict, deferred),)
    answer = {"kind": "person", "proposed": "spec-update", "value": value, "arbiter": verdict}
    return (person(spec, run, [*past, {**entry, "answer": answer}], "승인한 기준을 유지할 수 있는지 확인해 주세요."),)


def _answered(entry, name, value):
    record = dict(entry)
    answer = {"kind": name, "value": value}
    if "arbiter" in record:
        answer["arbiter"] = record.pop("arbiter")
    return {**record, "answer": answer}


def applied(repo: Path, path: Path, run, spec: dict, past: list[dict], entry: dict, answer: str):
    """The author's answer put into effect, and the implementer's next turn."""

    from . import specs
    got = [b for b in specs.blocks(answer)[1] if b["name"] in ANSWERS]
    if len(got) != 1 or "error" in got[0]:
        return person(spec, run, [*past, {**entry, "answer": {"kind": "refused", "text": answer[-2000:]}}],
                      f"상위 모델이 {', '.join(ANSWERS)} 중 하나로 답하지 않았다")
    name, value = got[0]["name"], got[0]["value"]
    oneshot = (spec.get("oneshot") or {}).get("stage") not in (None, "done")
    if name == "spec-update" and oneshot:
        check = entry.get("preflight") or {}
        if why := oneshot_preflight.problem(spec, value, check):
            entry["preflight_rejected"] = True
            specs.note(run, "검사 결과와 맞지 않는 변경 제안을 폐기하고 구현 단계에서 원인을 고칩니다.")
            return applied(repo, path, run, spec, past, entry, oneshot_preflight.guidance(why, check))
    history = [*past, _answered(entry, name, value)]
    held = [*past, {**entry, "answer": {"kind": "person", "proposed": name, "value": value}}]   # the person decides it
    from . import loop
    # A review loop's repair takes the answer as any turn does: a revision marks the loop's rounds stale
    # (`specs.revise`). The loop, the one sender of its turns, ends the step and sends the next turn as a new
    # step's repair (`loop.handed`). Held for the person, the spec could not move while the loop ran.
    looping = bool(loop.LOOPING.fullmatch(spec["state"]))
    if looping and spec.get("prerequisite_review"):
        # Its acceptance turn reports to the prerequisite controller (`prerequisite_review.advance`), which a
        # restarted step would leave: that review's answer stays the person's.
        return prerequisite_answer(spec, run, held, name, value)
    try:
        if name == "guidance":
            guidance(value)
            if oneshot and (why := fidelity.issue(spec, value["text"])):
                return person(spec, run, held, why)
            # `at`, the escalation's own moment: a reply that repeats the last one's text is still a new one
            # to deliver (the loop tells owed answers apart by equality, `loop.handed`).
            owed = {"kind": name, "rev": spec["rev"], "text": value["text"], "at": entry["ts"]}
            saved = guided(specs, spec, owed, looping, history)
            # The history write returns the raw run. Keep the escalating worker's projected OneShot lane.
            if not oneshot:
                spec = saved or spec
        elif oneshot and (not isinstance(value, dict) or not isinstance(value.get("reason"), str)):
            raise ValueError("원샷 설계 변경은 이유와 변경 항목을 담은 객체여야 한다")
        elif oneshot:
            from . import oneshot_stuck
            scoped(value, lambda one: oneshot_stuck.word(spec, one))
            if handled := _proposal(repo, path, run, spec, past, entry, value, oneshot_stuck, specs):
                return handled[0]
            return person(spec, run, held, f"상위 모델이 원샷 설계를 바꾸자고 답했다 ({name}) — 사람이 정한다")
        elif name == "spec-update":
            # A Stop sets the halt, then waits on `run.saving`: one before this check owns the result, one after
            # it answers once the revision, validation included, is saved, and no follow-up starts.
            with specs._files, run.saving:
                current = specs.load(spec["repo"], spec["id"])
                if run.halt.is_set():
                    return stopped(spec, run, [*past, {**entry, "answer": {"kind": "stopped", "value": value}}])
                owed = {"kind": name, "rev": current["rev"] + 1, "at": entry["ts"]}
                # Saved by the revision itself: it never stands without its escalation or the delivery it owes.
                current["escalations"] = history
                if looping:
                    current["handoff_owed"] = {**owed, "report_at": current.get("report_at")}
                specs.revise(repo, current, value, author=True, checkout=path)   # the tree the author read
                # A running session keeps the system prompt it started with: the revision goes in the turn.
                spec = specs.load(spec["repo"], spec["id"])
    except (ValueError, OSError) as exc:
        return person(spec, run, [*history[:-1], {**entry, "answer": {"kind": "refused", "error": str(exc)}}],
                      f"상위 모델의 답을 적용하지 못했다 — {exc}")
    specs.note(run, f"상위 모델이 `{name}` 로 답했다 — 구현을 이어 간다")
    if looping:   # a second sender would race the loop for the worktree; `handoff_owed` is saved above
        return lambda: None
    told = turn_for(path, spec, owed)
    if oneshot:   # a Stop pressed while this turn is recorded leaves the stage resumable instead
        from . import oneshot_answers, oneshot_build, oneshot_review
        run.checked = True   # handled: the stage's finalizer records no unchecked turn
        due, more = oneshot_answers.carried(spec["oneshot"], run)   # what the escalating turn was sent, bound now
        stage = oneshot_build.turn_stage(spec["oneshot"])   # a repair at the measurement answers as a build turn
        if stage == "build" and owed.get("kind") == "guidance" and spec["oneshot"].get("fix") == "review":
            repair_prompt = oneshot_review.build_turn(spec)
            due = getattr(repair_prompt, "refusal", None) or due
            told = told + "\n\n" + str(repair_prompt)
        told = oneshot_answers.composed(told + more, due)
        return oneshot_build.unless_stopped(run, spec["repo"], lambda: oneshot_build.send(spec["repo"], stage, told))
    return lambda: None if run.halt.is_set() else specs.again(path, run.chat, told, spec)
