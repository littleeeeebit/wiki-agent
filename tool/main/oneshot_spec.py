"""Guide the conversation and backend design through R1 before the build starts at `tests`.
The spec keeps the run, glossary, conversation, design and R1 decisions in `oneshot`. The separate
`requirements` field is checked by `oneshot_sheet.requirements`. See `docs/plans/oneshot/3-spec-backend.md`."""

from __future__ import annotations

import hashlib
import inspect
import json
import math
import re
import stat
import time
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

import gpu_profile
import gpu_queue
import requirement_fidelity as fidelity

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, StrictBool

from common import within as within

from . import oneshot_convergence_progress as progress
from . import oneshot_convergence, oneshot_convergence_pause as pause, oneshot_dev_lock, oneshot_exclusions as exclusions
from . import oneshot, oneshot_brief as brief, oneshot_owner_files, oneshot_sheet as sheet, oneshot_slice, oneshot_stop_policy, specs, work
from .oneshot_contract import design_prompt
from .oneshot_profile import (STAGE_ORDER, current, environment, held, kind_of, kinds_of, supported, stacked, tooled,
                              turn_stage, unsettled)

RUNNING = {"spec": "talk", "design": "design", "r1": "redesign"}   # a later stage's module adds its own
SHEETS = {"r1"}   # a stage whose sheet stands when its edit turn stopped
TURNS = {"tests", "build"}   # a stage run as a work turn (`oneshot_build.STAGES`), resumed by sending it again
PIPELINE = None   # The chapter router registers the background service at startup.
SCREEN_FIELDS = None   # The board and R2 sheet can also appear on the screen lane's rail row.
VIEWS: list = [oneshot_stop_policy.view_fields]   # a later stage's fields for the screen, `fn(spec) -> dict`
SUMMARIES: list = []   # a later stage's summary overlay, `fn(spec, out) -> dict`
RECOVERS: list = []   # a later stage's start-up repair of a run an earlier version left, `fn(repo, o)`
# A later stage's continuation of a ready review, `fn(repo, *, idle_only=True) -> bool`: the measurement stage's
# `continue_review` registers itself, so a read of a finished measurement reaches the review without an import
# from here back to the measurement stage.
CONTINUE: list = []
# A later stage's check of a parsed design sheet before it is accepted, `fn(spec, design)`; raises `ValueError`.
DESIGN_CHECKS: list = []
WATCHERS: list = []   # what a server read of a sliced run also settles, `fn(repo)`: `oneshot_build.reconcile`
MAX_TALK = 4_000

router = APIRouter()


def existing_folder(spec: dict) -> Path:
    """Read the same folder as the active store without migrating it during a poll."""
    name = f"spec-{spec['repo']}"
    if active := oneshot_slice.current(spec):
        name += f"-{active['id']}"
    return oneshot.folder(name, read_only=True)


def store(repo: str) -> oneshot.Store:
    """The lane's store: the active slice's while a slice's lane runs (key `spec:<repo>:<sid>`), else the run's
    (`spec:<repo>`), whose workers run in the screen lane so a screen turn reads the run's own record."""

    sid = oneshot_slice.lane()
    if sid and sid != oneshot_slice.SCREEN:
        spec = specs.load(repo, oneshot.BRANCH)
        if spec and oneshot_slice.find(spec, sid):
            return slice_store(repo, sid)
    def read() -> dict:
        with oneshot_slice.at(oneshot_slice.SCREEN):
            return spec_of(repo)["oneshot"]

    def write(**fields) -> dict:
        with oneshot_slice.at(oneshot_slice.SCREEN if sid else ""):
            return saved(repo, oneshot=fields)["oneshot"]

    st = oneshot.Store(f"spec:{repo}", read, write, "stage",
                       oneshot.folder(f"spec-{repo}"), lambda o: True)
    st.lane = oneshot_slice.SCREEN
    return st


def slice_store(repo: str, sid: str) -> oneshot.Store:
    """The active slice's store (`docs/plans/oneshot/26-pipeline-pr-slices.md`, "The active slice and its
    lifecycle"): its own key, folder and state, so one worker per lane holds."""

    def read() -> dict:
        with oneshot_slice.at(sid):
            return oneshot_slice.view(specs.load(repo, oneshot.BRANCH), sid)

    def write(**fields) -> dict:
        with oneshot_slice.at(sid):
            return saved(repo, oneshot=fields)["oneshot"]

    st = oneshot.Store(f"spec:{repo}:{sid}", read, write, "stage",
                       oneshot.folder(f"spec-{repo}-{sid}"), lambda o: True)
    st.lane = sid
    return st


def _screen_open(o: dict) -> bool:
    return bool(o.get("screen")) and o.get("stage") in oneshot_slice.SCREEN_STAGES


def spec_of(repo: str) -> dict:
    """The run's spec as this lane sees it: the active slice's view while a slice lane runs, the screen lane's
    view for a worked screen lane, the stored record otherwise."""

    spec = raw(repo)
    sid = oneshot_slice.lane()
    if sid and sid != oneshot_slice.SCREEN and oneshot_slice.find(spec, sid):
        return lane_view(spec, sid)
    return _run_view(spec, sid)


def _run_view(spec: dict, sid: str) -> dict:
    """A save and a read must expose the same screen contract, including on a request without a lane."""

    merged = spec.get("oneshot") or {}
    if (sid == oneshot_slice.SCREEN or not sid) and _screen_open(merged):
        return {**spec, "oneshot": oneshot_slice.screen_view(spec)}
    return spec


def lane_view(spec: dict, sid: str) -> dict:
    """Project the slice's branch and worktree together for build turns and server checks."""

    view = oneshot_slice.view(spec, sid)
    scoped = {**spec, "worktree": view.get("worktree") or spec.get("worktree"),
              "branch": view.get("branch") or spec.get("branch"), "base": "main", "oneshot": view}
    if (done := oneshot_slice.report_items(spec, view)) is not None:
        scoped["done"] = done
    return scoped


def raw(repo: str) -> dict:
    """The stored record, never a lane's view: what a lane write saves back."""

    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", repo):   # it came from the screen: a name, never a path
        raise HTTPException(404, "그런 저장소가 없다")
    spec = specs.load(repo, oneshot.BRANCH)
    if spec is None or "oneshot" not in spec:
        raise HTTPException(404, "원샷 명세가 없다")
    return spec


@pause.on_flush
def flush_convergence_pause(repo, lane):
    with oneshot._lock, oneshot_slice.at(lane):
        try:
            current = spec_of(repo)["oneshot"]
        except HTTPException as exc:
            if exc.status_code != 404:
                raise
            # A pre-bootstrap provider call has no slice clock.
            pause.consume_excluded_s(repo, lane)
            return
        if lane and lane != oneshot_slice.SCREEN and current.get("active_slice") != lane:
            pause.consume_excluded_s(repo, lane)
            return
        if delta := oneshot_convergence.record_excluded(current, repo, lane):
            saved(repo, oneshot=delta)


def saved(repo: str, **fields) -> dict:
    """Top-level spec fields and `oneshot` fields (`oneshot={...}` merges) written in one save. A slice lane's
    write lands in its slice record (`oneshot_slice.SLICE_FIELDS`), the rest on the run; outside a slice lane it
    merges on the run's own `oneshot`. Going back from the critique or past it, or dropping the frozen PC build,
    retires the look: no critique reads its shots again, so their secrets leave memory (`oneshot_front_build.MASKS`)."""

    with oneshot._lock:
        spec = raw(repo)
        before, changes = spec["oneshot"].get("stage"), fields.pop("oneshot", {})
        sid = oneshot_slice.lane()
        is_slice = bool(sid and sid != oneshot_slice.SCREEN and oneshot_slice.find(spec, sid))
        transition = "working" in changes or "stopped" in changes
        evidence = changes.get("reviews") or changes.get("measures")
        if transition or evidence:
            current = lane_view(spec, sid) if is_slice else spec
            if transition:
                changes = {**oneshot_convergence.clock(current["oneshot"], changes, repo=repo, lane=sid), **changes}
        if evidence:
            from . import oneshot_rrsi
            changes = {**changes, **oneshot_rrsi.update(current, changes)}
        rest = changes
        if is_slice:
            # Only the first pin initializes product conditions. A parallel lane may have read an empty list.
            if spec.get("done"):
                fields.pop("done", None)
            mine, rest = oneshot_slice.split(changes)
            if "built_head" in mine:
                mine["head"] = mine.pop("built_head")
            spec["oneshot"] = oneshot_slice.apply(spec["oneshot"], sid, mine, rest)
        else:
            spec["oneshot"] = {**spec["oneshot"], **changes}
            # An independent stop already prevents handoff. Keep its diagnosis and consume the pause.
            if changes.get("stopped") and spec["oneshot"].get("pause_for_rescue"):
                spec["oneshot"]["pause_for_rescue"] = False
        if rest.get("stage") in ("split", "board", "r2"):
            spec["oneshot"].pop("front_backend_gate_head", None)
        if rest.get("stage") == "split":
            spec["oneshot"].pop("redesign_backend_gate", None)
        spec.update(fields)
        specs.save(spec)
    merged = spec["oneshot"]
    # Compare the run/screen stage before and after: a slice's own stage never retires the screen look mask.
    at = [STAGE_ORDER.index(s) if s in STAGE_ORDER else -1 for s in (before, merged.get("stage"))]
    if 0 <= at[1] < STAGE_ORDER.index("critique") <= at[0] or rest.get("desktop_build", ()) is None:
        from . import oneshot_front_build   # it imports this module
        oneshot_front_build.MASKS.pop(repo, None)
    if is_slice:
        return lane_view(spec, sid)
    return _run_view(spec, sid)


@contextmanager
def lane_of(spec: dict):
    """The lane an HTTP request about the backend lane acts in: the active slice's while it has one, else the
    run's own. The screen lane's own endpoints never ask for it: they read the run's record."""

    o = spec.get("oneshot") or {}
    sid = o.get("active_slice") or ""
    if sid and oneshot_slice.find(spec, sid):
        with oneshot_slice.at(sid):
            yield sid
    else:
        yield ""


# -- S2 the spec conversation --------------------------------------------------------

def ended(reqs: list[dict], stack: list[dict] | None = None, kind: str = "webapp") -> str:
    """Empty when the conversation may end, or what is still open. The server decides, never the agent.
    `stack` is S2's, with the run's `kind`'s parts; an R1 edit (`None`) cannot change it."""

    if not [r for r in reqs if r["source"]["kind"] == "original"]:
        return "주인의 말에서 온 요구(`original`)가 하나도 없다"
    if open_ := [r["id"] for r in reqs if r["status"] == "undecided"]:
        return f"아직 정하지 않은 요구가 있다: {', '.join(open_)}"
    covered = {d for s in sheet.scenarios(reqs) for d in [s["id"], *s.get("depends_on", [])]}
    if bare := [r["id"] for r in reqs if r["source"]["kind"] == "original" and r["id"] not in covered]:
        return f"시나리오가 없는 원래 요구가 있다: {', '.join(bare)}"
    if stack is not None and (open_ := unsettled(stack, kind)):
        return f"주인이 아직 고르지 않은 스택: {', '.join(open_)}"
    return ""


def owner_words(o: dict) -> str:
    return "\n".join([o["sentence"], *[t["text"] for t in o.get("talk") or [] if t["role"] == "owner"]])


def kept(spec: dict, value, where: str) -> tuple[list[dict], list[dict]]:
    """An `oneshot-spec` block as the spec will store it: each kept requirement's stored `source`,
    a new one counted as a decision outside S2, no original requirement
    dropped, and no term the owner used renamed or removed."""

    reqs, glossary = sheet.requirement_block(value)
    previous, o = spec.get("requirements") or [], spec["oneshot"]
    sources = {r["id"]: r["source"] for r in previous}
    if gone := [r["id"] for r in previous if r["source"]["kind"] == "original" and r["id"] not in {x["id"] for x in reqs}]:
        raise ValueError(f"주인의 말에서 온 요구를 지웠다: {', '.join(gone)}")
    fidelity.requirements(spec, reqs, where)
    reqs = [{**r, "source": sources.get(r["id"]) or (r["source"] if where == "S2" else
                                                      {"kind": "decision", "locator": where})} for r in reqs]
    if where != "S2":   # which kinds a requirement applies to is the owner's, settled in S2: an edit keeps it
        scopes = {r["id"]: r.get("kinds") for r in previous}
        reqs = [{**{k: v for k, v in r.items() if k != "kinds"},
                 **({"kinds": scopes[r["id"]]} if scopes[r["id"]] else {})} if r["id"] in scopes else r for r in reqs]
    if found := sheet.cycle({r["id"]: r for r in reqs}):   # refused here, where the requirements can still change
        raise ValueError(f"요구의 `depends_on` 이 돌고 돈다 — {' → '.join(found)}")
    picked = kinds_of(o)   # an S2 turn and an R1 edit alike: a requirement names only the owner's kinds
    if beyond := [r["id"] for r in reqs if "kinds" in r and not (r["kinds"] and set(r["kinds"]) <= set(picked))]:
        raise ValueError(f"요구의 `kinds` 는 주인이 고른 종류({', '.join(picked)}) 가운데 하나 이상이다: {', '.join(beyond)}")
    # A later explicit exclusion retires the term itself. A mention in a definition does not
    # authorize removing the owner's unrelated term; its definition must still be corrected.
    blocked = exclusions.restricted(o)
    glossary = [g for g in glossary if not exclusions.hit(blocked, g["term"])]
    words = owner_words(o)
    if renamed := [g["term"] for g in o.get("glossary") or []
                   if g["term"] in words and not exclusions.hit(blocked, g["term"])
                   and g["term"] not in {x["term"] for x in glossary}]:
        raise ValueError(f"주인이 쓴 용어를 바꾸거나 지웠다: {', '.join(renamed)}")
    return reqs, glossary


def same(a, b) -> bool:
    """Equal values, types kept: `True` is not `1`, nor `"1"` (Python's `==` takes the first pair as one)."""

    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def unanswered(o: dict, stack: list[dict]) -> list[str]:
    """The parts `stack` marks `confirmed` that no owner's answer stands behind: confirmed already with the same
    choice, or offered in the stack before the question the owner has just answered, and nothing else. A PC app's
    build part, whose `tools` run on this PC, is confirmed only as the owner confirmed it with its own button
    (`confirm_build`): that exact choice and tool list, setups included, and no answer to any question.
    ponytail: that the answered question was about the stack is the prompt's to keep; the owner then sees the
    stack again on R1."""

    talk, before = o.get("talk") or [], {s["part"]: s for s in o.get("stack") or []}
    answered = len(talk) >= 2 and talk[-1]["role"] == "owner" and bool(talk[-2].get("choices"))
    build = o.get("confirmed_build")
    return [s["part"] for s in stack if s["status"] == "confirmed" and (
        not same(build, {"choice": s["choice"], "tools": s.get("tools")}) if tooled(s["part"], kinds_of(o)) else
        not (before.get(s["part"], {}).get("status") == "confirmed" and before[s["part"]]["choice"] == s["choice"])
        and not (answered and s["part"] in before))]


def spec_turn(final: str, spec: dict):
    final = oneshot.normalized(final)
    found = {m.group(1): m.group(2) for m in oneshot.BLOCK.finditer(final)}
    if "oneshot-spec" not in found:
        raise ValueError("`oneshot-spec` 블록이 하나 있어야 한다")
    value = json.loads(found["oneshot-spec"])
    reqs, glossary = kept(spec, value, "S2")   # refuses anything but an object first
    stack = stacked(value.get("stack") or [], kinds_of(spec["oneshot"]),
                    (current(spec["oneshot"].get("profile")) or {}).get("ci") == "github-actions")
    if early := unanswered(spec["oneshot"], stack):
        raise ValueError("주인이 답하기 전에 `confirmed` 로 둔 스택 부분이 있다 — 묶음을 묻고, 주인의 답을 받은 다음 턴에 "
                         f"확정한다: {', '.join(early)}")
    choices = None
    if "choices" in found:
        choices = json.loads(found["choices"])
        specs._shape("choices", choices)
        if len(choices.get("questions", [choices])) > 3:
            raise ValueError("한 번에 묻는 `choices` 는 세 개까지다")
        for q in choices.get("questions", [choices]):   # the answer is the picked labels, several joined with ", "
            labels = [o["label"].strip() for o in q["options"]]
            if len(set(labels)) != len(labels) or q.get("multi") and any("," in x for x in labels):
                raise ValueError("한 질문의 선택지는 `label` 이 서로 달라야 하고, 여럿을 고르는 질문의 `label` 에는 "
                                 "쉼표가 없어야 한다 — 답으로 고른 `label` 이 돌아온다")
    if (mismatch := value.get("kinds_mismatch")) is not None:
        if (not isinstance(mismatch, dict) or mismatch.get("requirement") not in {r["id"] for r in reqs}
                or not isinstance(mismatch.get("reason"), str) or not mismatch["reason"].strip()):
            raise ValueError("`kinds_mismatch` 는 `requirement`(요구 id)와 `reason` 을 가진 객체다")
        if choices:
            raise ValueError("`kinds_mismatch` 를 내는 턴은 아무것도 묻지 않는다")
        fidelity.check(spec, mismatch["reason"])
        mismatch = {"requirement": mismatch["requirement"], "reason": mismatch["reason"].strip()}
    said = oneshot.BLOCK.sub("", final).strip()
    return reqs, glossary, stack, choices, said, mismatch


def with_confirm_grant(spec: dict, o: dict, text: str) -> dict:
    """Apply owner-approved/rejected requirement edit decisions scoped strictly to `text`'s turn hash."""

    grant = o.get("req_confirm_grant") or {}
    if not grant or grant.get("asked") != hashlib.sha256(text.encode()).hexdigest():
        return spec
    return {**spec, "oneshot": {
        **spec["oneshot"],
        "confirmed_req_edits": list(grant.get("approved") or []),
        "rejected_req_edits": list(grant.get("rejected") or []),
    }}


def talk(repo: str) -> None:
    """One S2 turn: the requirements and glossary replaced whole, at most three questions asked."""

    spec = spec_of(repo)
    o = spec["oneshot"]
    text = (f"The owner's sentence:\n\n{o['sentence']}\n\nThe confirmed restatement:\n\n"
            f"{json.dumps(o['intent'], ensure_ascii=False)}\n\nThe environment profile:\n\n"
            f"{json.dumps(current(o['profile']), ensure_ascii=False)}\n\nThe stack so far:\n\n"
            f"{json.dumps(o.get('stack') or [], ensure_ascii=False)}\n\nThe requirements so far:\n\n"
            f"{json.dumps(spec.get('requirements') or [], ensure_ascii=False)}\n\nThe glossary so far:\n\n"
            f"{json.dumps(o.get('glossary') or [], ensure_ascii=False)}\n\nThe conversation so far:\n\n"
            + ("\n\n".join(f"[{t['role']}] {t['text']}" for t in o.get("talk") or []) or "(none yet: this is the first turn)"))
    initial, attached = oneshot.references(o)
    files, images = oneshot_owner_files.section(o.get("talk") or [], store(repo).folder)
    kinds = kinds_of(o)
    system = oneshot.prompt("spec-kinds") if len(kinds) > 1 else oneshot.prompt("spec", kinds[0])
    prompt_text = text + initial + files
    current_spec = with_confirm_grant(spec, o, prompt_text)
    found = oneshot.turned(store(repo), "spec", system, prompt_text, "oneshot-spec,choices",
                           lambda final, _: spec_turn(final, current_spec), images=(attached + images)[-oneshot_owner_files.MAX_IMAGES:],
                           tools=oneshot.WEB_READ_TOOLS)
    if found is None:
        return
    reqs, glossary, stack, choices, said, mismatch = found
    # A question asked in this turn waits for its answer, whatever else is settled.
    why = ended(reqs, stack, kinds) or ("주인의 답을 기다리는 질문이 있다" if choices else "")
    turns = [*(o.get("talk") or []), {"role": "agent", "text": said, "choices": choices, "ts": time.time()}]
    # The stack now lives in this spec, in version 3's shape, whatever version the run started at.
    fields = {"glossary": glossary, "stack": stack, "talk": turns, "version": max(o.get("version", 1), 3),
              "req_confirm": None, "req_confirm_grant": None}
    # A PC app's pressed build holds only while the stack still offers that build: replaced or dropped, it is gone.
    build = next(({"choice": s["choice"], "tools": s.get("tools")} for s in stack if tooled(s["part"], kinds)), None)
    fields["confirmed_build"] = o.get("confirmed_build") if same(o.get("confirmed_build"), build) else None
    if mismatch:   # the owner kept a requirement the run's kind cannot meet: every later stage builds that kind
        # One save: a server that dies after it never leaves the conversation open again.
        detail = f"`{mismatch['requirement']}` 는 이 실행의 종류로 만들 수 없다 — {mismatch['reason']}. 새 실행을 시작해 종류를 다시 골라라"
        with oneshot._lock:
            saved(repo, requirements=reqs, oneshot={**fields, "open": "", "working": None, "mismatch": mismatch,
                                                    "stopped": {"reason": "rekind", "detail": detail, "state": o["stage"]}})
        return
    if not why:
        saved(repo, requirements=reqs, oneshot={**fields, "open": ""})
        handoff(repo, "design", stage="design")
    else:
        saved(repo, requirements=reqs, oneshot={**fields, "open": why, "working": None})


def begin(repo: str) -> None:
    """At the commit point: the first S2 turn."""

    handoff(repo, "talk")


def rescue_stop(o):
    # An approved review can already have saved the next stage before releasing its hold.
    stage = "review" if o["stage"] == "split" else o["stage"]
    return {"stage": stage, "working": None, "pause_for_rescue": False,
            "stopped": {"reason": "rescue", "state": stage, "detail": "조각 분리를 위해 작업을 멈췄습니다."}}


@contextmanager
def worker_handoff(store, *, defer_to_turn=False):
    """Keep the pause decision and the next worker's state change under the same run lock."""
    with oneshot._lock:
        o = store.get()
        if (o.get("stopped") or {}).get("reason") == "rescue":
            yield None
        elif o.get("pause_for_rescue") and not o.get("slices"):
            if not (defer_to_turn and o.get("inflight")):
                store.put(**rescue_stop(o))
            yield None
        else:
            yield o


def pause_worker(store):
    with worker_handoff(store) as current:
        return current is None


def handoff(repo: str, work: str, **fields) -> None:
    """The next stage started by the stage before it. A refusal (the server going down) leaves the
    new stage stopped with `restart`, so `[재개]` takes it on."""

    try:
        start(repo, work, **fields)
    except HTTPException:
        saved(repo, oneshot={**fields, "working": None})
        store(repo).stop("restart", "서버가 꺼지는 중이라 다음 단계를 시작하지 못했다")


# -- S3 the backend design -------------------------------------------------------------

def blocks(final: str) -> dict:
    """Every fenced block of an answer, each once and each JSON."""

    found = {}
    for m in oneshot.BLOCK.finditer(oneshot.normalized(final)):
        if m.group(1) in found:
            raise ValueError(f"`{m.group(1)}` 블록이 둘 이상이다")
        try:
            found[m.group(1)] = json.loads(m.group(2))
        except ValueError as exc:
            raise ValueError(f"`{m.group(1)}` 블록이 JSON 이 아니다 — {exc}") from exc
    return found


def marked(items: list[str], comments: dict, reach: list[str], old: dict, new: dict, decisions: dict) -> tuple[dict, dict]:
    """After an edit turn, `(marks, decisions kept)`: an edited, a changed or a re-shown item loses its approval."""

    marks = {}
    for item in items:
        if item in comments:
            marks[item] = "edited"
        elif old.get(item) != new.get(item):
            marks[item] = "consequence"
        elif item in reach:
            marks[item] = "again"
    return marks, {k: v for k, v in decisions.items() if k not in marks and v.get("approve")}


def _soft_warnings(
    spec: dict, design: dict, reqs: list[dict], glossary: list[dict], merge,
) -> tuple[list[str], list[str]]:
    warnings = sheet.soft(design, reqs, glossary)
    if merge is None or not warnings:
        return warnings, warnings
    o = spec["oneshot"]
    prior = set(sheet.soft(o["design"], spec.get("requirements") or [], o.get("glossary") or []))
    return warnings, [w for w in warnings if w not in prior]


def _check_partial_scope(spec: dict, design: dict, reqs: list[dict], partial: set[str] | None) -> None:
    if partial is None:   # an approval outside the reach survives, so nothing outside it may move
        return
    allowed = partial | set(spec["oneshot"].get("confirmed_req_edits") or ())
    old, new = sheet.every(spec["oneshot"]["design"], spec.get("requirements") or []), sheet.every(design, reqs)
    if moved := sorted(i for i in old if i not in allowed and old[i] != new.get(i)):
        raise ValueError(f"고치라고 한 범위 밖 항목을 바꾸거나 지웠다: {', '.join(moved)} — 그대로 두어라")


def design_turn(final: str, attempt: int, spec: dict, partial: set[str] | None = None, merge=None):
    found = merge(blocks(final)) if merge else blocks(final)   # a rewrite's changes laid over the stored design
    reqs, glossary = spec.get("requirements") or [], spec["oneshot"].get("glossary") or []
    if partial is not None and "oneshot-spec" in found:
        value = found["oneshot-spec"]
        if merge:
            where = f"빌드 중 설계 변경 {len(spec['oneshot'].get('retold') or []) + 1}"
            previous = {r["id"]: r for r in reqs}
            # A rewrite can omit provenance and status. Never infer owner confirmation for a new item.
            defaults = {"source": {"kind": "decision", "locator": where}, "status": "assumed"}
            items = []
            for item in value["requirements"]:
                old = previous.get(item["id"], defaults)
                items.append({"source": old["source"], "status": old["status"], **item})
            value = {**value, "requirements": items}
        else:
            where = f"R1 {spec['oneshot']['r1']['round']}회차 고침"
        reqs, glossary = kept(spec, value, where)
        if why := ended(reqs):
            raise ValueError(why)
    kind = kinds_of(spec["oneshot"])
    design = sheet.parsed(found, kind)
    exclusions.design(spec["oneshot"], reqs, design, glossary)
    fidelity.design_changes(spec, design)
    _check_partial_scope(spec, design, reqs, partial)
    sheet.checked(design, reqs, glossary, spec["oneshot"]["profile"], kind)
    for check in DESIGN_CHECKS:
        check(spec, design)
    warnings, fresh = _soft_warnings(spec, design, reqs, glossary, merge)
    if fresh and attempt == 0:
        raise ValueError("다음을 고쳐 다시 내라 — " + " / ".join(fresh[:12]))
    return design, reqs, glossary, warnings


def design_text(spec: dict) -> str:
    o = spec["oneshot"]
    return (exclusions.prompt(o) + f"The owner's sentence:\n\n{o['sentence']}\n\nThe confirmed restatement:\n\n"
            f"{json.dumps(o['intent'], ensure_ascii=False)}\n\nThe environment profile and the stack:\n\n"
            f"{environment(o)}\n\nThe requirements:\n\n"
            f"{json.dumps(spec.get('requirements') or [], ensure_ascii=False)}\n\nThe glossary:\n\n"
            f"{json.dumps(o.get('glossary') or [], ensure_ascii=False)}\n")


def design(repo: str) -> None:
    """One S3 turn in the worktree, read-only; the server checks the blocks and shows the sheet."""

    spec = spec_of(repo)
    kind = kinds_of(spec["oneshot"])
    found = oneshot.turned(store(repo), "design", design_prompt(kind), design_text(spec), sheet.blocks(kind),
                           lambda final, attempt: design_turn(final, attempt, spec), Path(spec["worktree"]),
                           tools=oneshot.WEB_READ_TOOLS)
    if found is None:
        return
    made, _, _, warnings = found
    saved(repo, oneshot={"design": made, "design_author": store(repo).get()["answering"]["design"],
                         "stage": "r1", "working": "brief",
                         "r1": {"round": 1, "decisions": {}, "marks": {}, "warnings": warnings}})
    briefed(repo)


def briefed(repo: str, gate: str = "r1") -> None:
    """A review's brief for what was just saved (`oneshot_brief`); it clears `working` whatever happens."""

    brief.write(store(repo), lambda: spec_of(repo), lambda **f: saved(repo, oneshot=f), gate)


def briefing(repo: str, gate: str, fields: dict):
    """A review opened from a stage that holds the worktree (`oneshot_review.holding`): saved under
    `working: brief`, and the brief written by what this returns, once the tree is let go: it reads none."""

    o = {**spec_of(repo)["oneshot"], **fields}
    if held(o):   # this version ends before the review it would open: the run waits there, its rounds kept
        saved(repo, oneshot={**{k: v for k, v in fields.items() if k != gate}, "working": None,
                             "stopped": kind_stop(o["stage"])})   # the review's opening is never written
        return None
    saved(repo, oneshot={**fields, "working": "brief"})
    return lambda: briefed(repo, gate)


# -- R1 the sheet and its decisions ------------------------------------------------------

def redesign(repo: str, comments: dict[str, str], reach: list[str]) -> None:
    """The owner's edits and everything built on them, regenerated in one turn and checked whole."""

    spec = spec_of(repo)
    text = (design_text(spec) + f"\nThe current design:\n\n{json.dumps(spec['oneshot']['design'], ensure_ascii=False)}"
            f"\n\nThe owner edited these items, with these comments:\n\n{json.dumps(comments, ensure_ascii=False)}"
            f"\n\nReplace every item in this set and keep the rest as it is: {', '.join(reach)}. Return every "
            "design block in full, and an `oneshot-spec` block in full when a requirement changes.\n")
    kind = kinds_of(spec["oneshot"])
    current_spec = with_confirm_grant({**spec, "oneshot": {**spec["oneshot"], "edit_comments": comments}},
                                      spec["oneshot"], text)
    found = oneshot.turned(store(repo), "design", design_prompt(kind), text, sheet.blocks(kind) + ",oneshot-spec",
                           lambda final, attempt: design_turn(final, attempt, current_spec, set(reach)), Path(spec["worktree"]),
                           tools=oneshot.WEB_READ_TOOLS)
    if found is None:
        return
    made, reqs, glossary, warnings = found
    old = sheet.every(spec["oneshot"]["design"], spec.get("requirements") or [])
    new = sheet.every(made, reqs)
    r1 = spec["oneshot"]["r1"]
    marks, decisions = marked(sheet.decidable(made, reqs), comments, reach, old, new, r1["decisions"])
    saved(repo, requirements=reqs, oneshot={
        "design": made, "design_author": store(repo).get()["answering"]["design"], "glossary": glossary, "working": "brief",
        "req_confirm": None, "req_confirm_grant": None,
        "r1": {"round": r1["round"] + 1, "decisions": decisions, "marks": marks, "warnings": warnings}})
    briefed(repo)


def approved(repo: str) -> None:
    """Every item approved: the design files written into the worktree and committed, and the build may begin.
    A run whose design carries a slice plan starts its first slice's tests turn instead of one branch's."""

    spec = spec_of(repo)
    o = spec["oneshot"]
    head = design_committed(repo, f"Record the approved {'core' if 'modules' in o['design'] else 'backend'} design "
                          f"(R1 round {o['r1']['round']})")
    if head:
        files = design_files(o)
        # What the build reads first (`handoff`): the design just committed governs, and the spec model that
        # wrote it answers the builder's escalations.
        base = dict(task={"kind": "feature", "what": spec["goal"]},
                    precedence=[{"ref": f, "role": "current", "why": "the approved design"} for f in files], escalate=[],
                    author=o.get("design_author") or oneshot.role_config("design", store(repo)))
        if o["design"].get("slices"):
            slices = oneshot_slice.plan(o["design"]["slices"], spec)
            saved(repo, **base, oneshot={"stage": "slices", "design_head": head, "working": None,
                                         "slices": slices, "active_slice": slices[0]["id"]})
        else:
            saved(repo, **base, oneshot={"stage": "tests", "design_head": head, "working": "tests"})   # the turn comes next


def design_files(o: dict) -> dict:
    """The design files a run's worktree holds, each with what renders it: a core's (an Android app's, or the one
    several kinds share) sheet and module contracts the tests are written from, a web app's endpoints among several
    kinds as its API; else the backend's sheet and API."""

    if "modules" in o["design"]:
        return {f"docs/design/{n}": r for n, r in {"core.md": sheet.sheet, "core.json": sheet.core,
                                                   **({"api.yaml": sheet.openapi} if "api" in o["design"] else {})}.items()}
    return {"docs/design/backend.md": sheet.sheet, "docs/design/api.yaml": sheet.openapi}


def design_committed(repo: str, message: str, spec: dict | None = None) -> str | None:
    """The design as the spec holds it now (or as `spec`, one not saved yet, holds it), written into the worktree's
    design files and committed with `message`: the new HEAD, or `None` after stopping with `folder`. R1's approval
    records it, and so does a design the owner changed during the build (`oneshot_tell.retell`)."""

    spec = spec or spec_of(repo)
    tree, o = own_tree(spec), spec["oneshot"]
    docs = tree and (tree / "docs" / "design").resolve()
    if not tree or not docs.is_relative_to(tree):
        store(repo).stop("folder", wrong_tree(spec))
        return None
    written = design_files(o)
    files = list(written)
    if linked := [f for f in files if (tree / f).is_symlink() or not (tree / f).resolve().is_relative_to(tree)]:
        store(repo).stop("folder", f"설계 문서 자리가 작업트리 밖을 가리킨다: {', '.join(linked)}")
        return None
    docs.mkdir(parents=True, exist_ok=True)
    for name, render in written.items():
        (tree / name).write_text(render(spec), encoding="utf-8", newline="\n")
    return commit(repo, tree, files, message)


def tree_owner(spec: dict) -> dict:
    """R1 and the screen read the run even when active_slice is set. Only a projected slice carries its id."""
    o = spec.get("oneshot") or {}
    part = oneshot_slice.current(spec)
    if part and o.get("id") == part["id"]:
        return part
    return o.get("screen") or {"branch": oneshot.BRANCH}


def wrong_tree(spec: dict) -> str:
    return f"작업트리가 `{tree_owner(spec).get('branch') or '?'}` 브랜치의 그 작업트리가 아니다: {spec['worktree']}"


def own_tree(spec: dict) -> Path | None:
    """Match the recorded checkout and its exact branch before writing or approving a design."""

    tree = Path(spec["worktree"]).resolve()
    owner = tree_owner(spec)
    if not tree.is_dir() or not owner.get("branch"):
        return None
    if "id" in owner:
        root = specs.channels.repo_for(spec["repo"])
        if not root or not owner.get("worktree") or Path(owner["worktree"]).resolve() != tree:
            return None
        common = ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"]
        expected = specs.sh(common, Path(root), 30).stdout.strip()
        if not expected or specs.sh(common, tree, 30).stdout.strip() != expected:
            return None
    top = specs.sh(["git", "rev-parse", "--show-toplevel"], tree, 30).stdout.strip()
    branch = specs.sh(["git", "branch", "--show-current"], tree, 30).stdout.strip()
    return tree if top and Path(top).resolve() == tree and branch == owner["branch"] else None


def commit(repo: str, tree: Path, files: list[str], message: str) -> str | None:
    """Exactly `files` committed, whatever else is staged: the new HEAD, or `None` after stopping with `folder`."""

    for args in (["add", "--", *files], ["commit", "-m", message, "--", *files]):
        if args[0] == "commit" and not specs.sh(["git", "diff", "--cached", "--quiet", "--", *files], tree, 60).returncode:
            break   # every file matches HEAD (a rewrite retried after its commit): HEAD holds the design
        done = specs.sh(["git", *args], tree, 60)
        if done.returncode and not re.search("nothing to commit|no changes added", done.stdout + done.stderr):
            store(repo).stop("folder", f"설계 문서를 커밋하지 못했다 — {(done.stderr or done.stdout).strip()[-300:]}")
            return None
    return specs.sh(["git", "rev-parse", "HEAD"], tree, 30).stdout.strip()


def _orphan_paths(tree: Path) -> tuple[list[str], list[str]]:
    """Uncommitted dirty non-hook, non-harvested paths in `tree` as `(tracked, untracked)`."""
    done = specs.sh(["git", "-c", "core.quotepath=off", "status", "--porcelain", "-z", "-uall"], tree, 30)
    if done.returncode or not done.stdout:
        return [], []
    tokens = done.stdout.split("\0")
    tracked, untracked, i = [], [], 0
    while i < len(tokens):
        row = tokens[i]
        i += 1
        if len(row) < 4:
            continue
        xy, rel = row[:2], row[3:]
        old = tokens[i] if (xy[0] in "RC" or xy[1] in "RC") and i < len(tokens) else ""
        if old:
            i += 1
        if specs._is_ignored_status(tree, xy, rel):
            continue
        if xy == "??":
            untracked.append(rel)
        else:
            tracked.append(rel)
            if old:
                tracked.append(old)
    return sorted(set(tracked)), sorted(set(untracked))


def _backup_orphan(tree: Path, folder: Path, tracked: list[str], untracked: list[str]) -> None:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        diff = specs.sh(["git", "-c", "core.quotepath=off", "diff", "HEAD", "--", *tracked], tree, 60).stdout if tracked else ""
        header = f"# tracked: {', '.join(tracked)}\n# untracked: {', '.join(untracked)}\n"
        (folder / f"orphan-work-{time.time_ns()}.patch").write_text(header + diff, encoding="utf-8")
    except OSError:
        pass


def _unlink_orphan(tree: Path, paths: list[str]) -> None:
    root = tree.resolve()
    for rel in paths:
        target = tree / rel
        if not target.is_symlink() and not target.resolve().is_relative_to(root):
            continue
        if target.is_symlink() and not target.parent.resolve().is_relative_to(root):
            continue
        target.unlink(missing_ok=True)
        parent = target.parent
        while parent != tree and parent.resolve().is_relative_to(root):
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent


def retire_orphan_work(spec: dict, folder: Path) -> list[str]:
    """Archive and discard uncommitted orphan build edits before a design-changed retell enters `tests`."""
    tree = own_tree(spec)
    if not tree:
        return []
    tracked, untracked = _orphan_paths(tree)
    if not tracked and not untracked:
        return []
    _backup_orphan(tree, folder, tracked, untracked)
    remove = list(untracked)
    if tracked:
        specs.sh(["git", "reset", "-q", "HEAD", "--", *tracked], tree, 60)
        listed = specs.sh(["git", "-c", "core.quotepath=off", "ls-tree", "-z", "--name-only", "HEAD", "--", *tracked], tree, 30)
        in_head = {p for p in listed.stdout.split("\0") if p}
        if restore := sorted(p for p in tracked if p in in_head):
            specs.sh(["git", "checkout", "--", *restore], tree, 60)
        remove.extend(p for p in tracked if p not in in_head)
    _unlink_orphan(tree, sorted(set(remove)))
    return sorted(set(tracked) | set(untracked))


def decided(items: list[str], earlier: dict, given: dict) -> tuple[dict, dict[str, str]]:
    """A sheet's decisions merged over the earlier ones, `(decisions, edit comments)`; every item needs one."""

    if unknown := sorted(set(given) - set(items)):
        raise HTTPException(400, f"시트에 없는 항목이다: {', '.join(unknown)}")
    decisions = {**earlier, **given}
    if missing := [i for i in items if i not in decisions]:
        raise HTTPException(400, f"아직 정하지 않은 항목이 있다: {', '.join(missing)}")
    comments = {}
    for item, d in decisions.items():
        if d.get("approve") is True and not d.get("edit"):
            continue
        if not isinstance(d.get("edit"), str) or not d["edit"].strip():
            raise HTTPException(400, f"{item}: 승인하거나 고칠 내용을 적어라")
        comments[item] = d["edit"].strip()
    return decisions, comments


WORKERS = {"talk": talk, "design": design, "redesign": redesign}   # a later stage's module adds its own
ENTRIES: dict = {}   # a stage's own module registers how another stage starts its worker: `oneshot_review.begin`


def start(repo: str, work: str, *args, **fields) -> None:
    """Starts a stage's worker. A run held at its kind's stop (`held`), or moving into it with `fields`, starts
    nothing past S2 whatever its saved stop says: the stop is put back and the start refused. A held run moved
    back to the frontend build or later is refused too: its frozen build and looks are what it waits with."""

    o = specs.load(repo, oneshot.BRANCH)["oneshot"]
    stage = fields.get("stage") or o.get("stage")
    back = held(o) and stage in STAGE_ORDER and STAGE_ORDER.index(stage) >= STAGE_ORDER.index("build-front")
    if work != "talk" and (back or held({**o, "stage": stage})):
        stop = waiting(repo, o).get("stopped") or {}
        raise HTTPException(409, stop.get("detail") or "이 실행의 다음 단계는 다음 버전에서 이어진다")
    oneshot.start_worker(store(repo), work, WORKERS[work], (repo, *args), fields)


def kind_released(name: str, o: dict) -> None:
    """A stop this version does not keep for its kind is released: the board is the owner's, the rest restarts."""

    stop = o.get("stopped") or {}
    if stop.get("reason") == "kind" and not held(o):
        # The owner's board needs no worker: released, it is theirs to submit again (a PC app's, from 9e2c).
        saved(name, oneshot={"stopped": None if o.get("stage") == "board" else {
            **stop, "reason": "restart", "detail": "이 버전은 이 단계를 이어 간다 — [재개]를 누르면 시작한다"}})


def pending_build_turn(o: dict) -> bool:
    """At startup a saved tests/build stage can have lost its dispatch before the next worker claimed it."""
    return (o.get("stage") in ("tests", "build") and not o.get("stopped") and not o.get("paused")
            and not o.get("merge"))


def restarted_run(name: str, o: dict) -> None:
    """A run left `working`, or a spec handed over with no turn: its cut turn is charged and its stop kept."""

    if (o.get("working") or (not o.get("slices") and pending_build_turn(o))
            or (o.get("stage") == "spec" and not o.get("talk") and not o.get("stopped") and handed(o))):
        oneshot.restarted(store(name))
        # A held run cut mid-turn (an older version's `working` at its kind's stop): its stop is the kind's,
        # never a `restart` the owner's `[재개]` would only be refused on.
        waiting(name, specs.load(name, oneshot.BRANCH)["oneshot"])


def recover() -> list[tuple[str, str]]:
    """Recover holds first. Dispatch clean restart checkpoints after all subsystems have recovered."""
    from . import oneshot_build   # it imports this module
    pending = []
    for folder in specs.SPECS.glob("*"):
        spec = specs.load(folder.name, oneshot.BRANCH) if folder.is_dir() else None
        o = (spec or {}).get("oneshot") or {}
        if o and spec.get("adapter"):   # a restart can cut a turn before its end clears the adapter grant
            saved(folder.name, adapter=False)
        for repair in RECOVERS if o else ():
            repair(folder.name, o)
            o = specs.load(folder.name, oneshot.BRANCH)["oneshot"]
        if o and (repair := brief.recovered(o)):   # a brief the server went down writing, or its orphaned turn
            o = saved(folder.name, oneshot=repair)["oneshot"]
        if o and o.get("inflight") and not o.get("working"):   # a stopped run's turn whose end failed to clear it
            o = saved(folder.name, oneshot=oneshot.settled(o))["oneshot"]   # nothing runs at start: charged as cut
        o = waiting(folder.name, o) if o else o
        if o and o.get("stage") == "pr" and "desktop" in kinds_of(o) and o.get("attached") == o.get("final_head") \
                and o.get("attached") and not o.get("working"):   # 9e6b held this run: its stop, kept or lost
            o = saved(folder.name, oneshot={"attached": None, "stopped": o.get("stopped") or kind_stop("pr")})["oneshot"]
        kind_released(folder.name, o)
        restarted_run(folder.name, o)
        _recovered_slices(oneshot_build, folder.name, o)   # a cut slice's worker, or a merge left `merging`
        o = specs.load(folder.name, oneshot.BRANCH)["oneshot"] if o else o
        if o and (oneshot_slice.current({"oneshot": o}) or o).get("stage") == "measure":
            for resume in CONTINUE:
                resume(folder.name, idle_only=True)
        if o and turn_stage(o) in TURNS and (o.get("stopped") or {}).get("reason") == "restart" and not held(o):
            oneshot_build.resolve_tools(folder.name, turn_stage(o))   # a PC app's tool gone meanwhile: `toolchain`
        if o:
            row = oneshot_slice.current({"oneshot": o}) or o
            stop = row.get("stopped") or {}
            if (stop.get("continue_scope") or stop.get("continue_review")
                    or stop.get("continue_arbiter") or stop.get("continue_triage")):
                pending.append((folder.name, o.get("active_slice") or ""))
    return pending


def continue_interrupted(repo: str, sid: str) -> None:
    from . import oneshot_build as build, oneshot_rrsi as rrsi
    with oneshot_slice.at(sid):
        spec = spec_of(repo)
        o = spec["oneshot"]
        stop = o.get("stopped") or {}
        stage = turn_stage(o)
        if (stop.get("reason") != "restart"
                or (raw(repo)["oneshot"].get("active_slice") or "") != sid
                or o.get("working") or o.get("inflight") or o.get("owner_watch") or o.get("owner_note")
                or o.get("paused") or o.get("fix_merge") or held(o)):
            return
        if stage == "review":
            target = o.get("review_head") or o.get("built_head") or ""
            if not target or stop.get("continue_review") != target:
                return
            resume_run(repo, None, spec, automatic=True)
            return
        if stage == "conflict" and stop.get("continue_arbiter"):
            target = o.get("review_head") or o.get("built_head") or ""
            if not target or stop.get("continue_arbiter") != target or not o.get("conflicts"):
                return
            from . import oneshot_arbiter
            saved(repo, oneshot={"stopped": None, "working": "arbiter"})
            oneshot_arbiter.begin(repo)
            return
        if followup := stop.get("continue_triage"):
            from . import oneshot_defect_triage
            if not oneshot_defect_triage.eligible(spec):
                return
            saved(repo, oneshot={"stopped": None, "working": "triage"})
            oneshot_defect_triage.begin(repo, followup=str(followup))
            return
        if (stage not in ("tests", "build")
                or stop.get("continue_scope") != rrsi.scope(o, stage)
                or stop.get("continue_stamp") != build.revision_stamp(Path(spec["worktree"]))):
            return
        resume_run(repo, None, spec, automatic=True)


def _terminal_close(repo: str, spec: dict, terminal) -> dict | None:
    """The kept result's own report, when it is the run's next step; `None` otherwise (409 for an unreadable one)."""

    if not terminal.maintenance(spec):
        return None
    try:
        return view(terminal.close(repo, terminal.report(Path(spec["worktree"]), spec)))
    except (ValueError, OSError) as exc:
        raise HTTPException(409, str(exc)) from exc


def _recovered_slices(build, name: str, o: dict) -> None:
    """A sliced run's own start-up repair: a slice whose worker was running, or a merge left `merging`."""

    if o.get("slices"):
        build.recover_slices(name, o)


def waiting(repo: str, o: dict) -> dict:
    """A run at the stage this version waits at keeps its `kind` stop: a stop or a shutdown that landed between
    that stage's save and its hand-off replaced it, and must not make the stage resumable. A PC app's frozen build
    whose copy is gone, or whose HEAD the worktree has left, holds nothing: it is dropped, a run past the frontend
    build goes back to it, and `[재개]` builds again. An earlier version's run held at `build-front` with its build
    frozen and its stop lost is left resumable too: this version looks at that build in the same check."""

    # From S8 on the frozen build is used no more, and the README turn's commit moves HEAD past it by design: the
    # installer S8 attaches is the final gate's own.
    front, used = STAGE_ORDER.index("build-front"), o.get("stage") not in ("pr", "done")
    if (build := o.get("desktop_build")) and used and not o.get("working") and not standing(repo, build):
        stage = "build-front" if o.get("stage") in STAGE_ORDER and STAGE_ORDER.index(o["stage"]) > front \
            else o.get("stage")
        o = saved(repo, oneshot={"desktop_build": None, "stage": stage, "stopped": {
            "reason": "restart", "state": stage,
            "detail": "얼린 PC 앱 빌드가 없거나 작업트리의 HEAD 가 바뀌었다 — [재개]를 누르면 다시 빌드한다"}})["oneshot"]
    elif build and o.get("stage") == "build-front" and not o.get("working") and not o.get("stopped"):
        o = saved(repo, oneshot={"stopped": {"reason": "restart", "state": "build-front",
                                             "detail": "얼린 PC 앱 빌드에서 멈췄다 — [재개]를 누르면 다시 빌드하고 검사한다"}})[
            "oneshot"]
    if held(o) and not o.get("working") and (o.get("stopped") or {}).get("reason") != "kind":
        return saved(repo, oneshot={"stopped": kind_stop(o["stage"])})["oneshot"]
    return o


def standing(repo: str, build: dict) -> bool:
    """A frozen build still stands unless it is shown not to: its copy, program or manifest is gone, the copy is no
    longer what its manifest and saved identity record (`oneshot_desktop.altered`), or the worktree is read at
    another HEAD than the one its gate passed. A file or HEAD that cannot be read keeps it, never a startup."""

    try:   # a record missing what a frozen build always carries holds nothing to start
        app, head = Path(build["folder"]), str(build["head"])
        needed = (app / build["launch"]["program"], app.parent / "manifest.json")
    except (KeyError, TypeError):
        return False
    unread = False
    for path in needed:   # each read, so one unreadable file never hides another shown missing
        try:
            if not stat.S_ISREG(path.stat().st_mode):
                return False
        except (FileNotFoundError, NotADirectoryError, ValueError):   # gone, or a path no file can have
            return False
        except OSError:   # there, but unreadable now: not shown gone
            unread = True
    try:   # read whatever else is unreadable: a moved HEAD shows the build stale on its own
        done = specs.sh(["git", "rev-parse", "HEAD"], Path(spec_of(repo)["worktree"]))
        if done.returncode == 0 and done.stdout.strip() != head:
            return False
    except Exception:   # a timeout, a missing Git or worktree: unread, so not shown changed
        pass
    if unread:
        return True
    from . import oneshot_desktop   # the copy against its manifest and the saved identity
    try:
        return not oneshot_desktop.altered(build)
    except ValueError:   # a manifest that is no JSON: damaged
        return False
    except OSError:   # unreadable now: not shown changed
        return True


def kind_stop(stage: str) -> dict:
    """The `kind` stop at `stage`, where this version's run ends."""

    return {"reason": "kind", "state": stage, "detail": "이 버전은 여기까지 이어 간다 — 다음 단계는 다음 버전에서 이어진다"}


def handed(o: dict) -> bool:
    """The run's commit point is written: the spec, not the bootstrap, owns what comes next."""

    try:
        return bool(oneshot.load(o.get("run") or "").get("committed"))
    except HTTPException:
        return False


# -- HTTP ---------------------------------------------------------------------------------

class Say(BaseModel):
    text: str


class Decisions(BaseModel):
    decisions: dict[str, dict]
    reading: dict = {}   # how the sheet was read: `seconds` open and the folds `opened`
    source: str = ""   # the gate the owner saw (`oneshot_brief.shown`); any other is refused with 409
    lines: dict[str, dict] = {}   # the brief: one decision per confirmation line, by key
    rest: bool = False   # the brief: approve every item no line or sheet decision covers
    # The owner's explicit authorization for this run's backend slice auto-merge (`26-pipeline-pr-slices.md`,
    # "R1: the slice plan and the authorization"): its own field, never a sheet item and never filled by `rest`.
    slice_merge: StrictBool | None = None


def on_brief(spec: dict, gate: str, items: list[str], body) -> tuple[dict, bool]:
    """A review's submission as item decisions for `decided`, and whether it was made on the brief. It must
    name the gate the owner saw (`source`, 409 otherwise). On the brief (`lines` or `rest`), every line is
    checked first and then reduced (`oneshot_brief.reduced`); an edit saved before an edit turn that failed
    is still pending, and `rest` never approves it away."""

    gate_now = brief.shown(spec, gate)
    if body.source != gate_now["source"]:
        raise HTTPException(409, "시트가 그 사이 바뀌었다 — 다시 불러와 새 시트로 정하라")
    if not (body.lines or body.rest):
        return body.decisions, False
    if "lines" not in gate_now:
        raise HTTPException(409, "이 시트에는 요약이 없다 — 항목마다 정하라")
    pending = {i for i, d in spec["oneshot"][gate]["decisions"].items() if (d or {}).get("edit")}
    try:
        return brief.reduced(gate_now["lines"], body.lines, body.decisions, body.rest,
                             [i for i in items if i not in pending]), True
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


WAITS = {"r1", "board", "r2", "r3"}   # stages that wait for the owner; `spec` waits on the agent's question


def read(o: dict, gate: str, given: dict, edited, briefed: bool = False) -> dict:
    """`oneshot.reading` with one more submission of `gate`: the round, the seconds the sheet was open,
    the folds opened, the items edited with their comments (`edited`, item → comment) and whether it was
    decided on the brief. The sheet's decisions drop a comment once it is applied, so this is where S8
    finds what the owner changed."""

    seconds = given.get("seconds")
    try:   # `1e309` arrives as inf and `10**400` overflows a float: neither could be sent back as JSON
        seconds = float(seconds) if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) else None
    except OverflowError:
        seconds = None
    opened = given.get("opened")
    entry = {"round": (o.get(gate) or {}).get("round", 1),
             "seconds": round(seconds, 1) if seconds is not None and math.isfinite(seconds) and seconds >= 0 else None,
             "opened": sorted({x for x in opened if isinstance(x, str)})[:20] if isinstance(opened, list) else [],
             "edited": sorted(edited), "edits": {i: edited[i] for i in sorted(edited)}, "brief": briefed}
    earlier = o.get("reading") or {}
    return {**earlier, gate: [*(earlier.get(gate) or []), entry]}


def active_lane(spec: dict) -> dict:
    if spec["oneshot"].get("stage") == "r1":
        return {}  # A reopened design review belongs to the run, even with prior slice records.
    if active := oneshot_slice.current(spec):
        return active
    o = spec["oneshot"]
    screen = not o.get("active_slice") and _screen_open(o)
    for lane in oneshot_slice.lanes(o):
        if lane.get("status") in ("queued", "merged", "paused"):
            continue
        if screen and (lane.get("status") == "stopped" or lane.get("stopped") and not lane.get("working")):
            continue
        return lane
    return {}


def displayed_slice(spec: dict) -> str:
    """Show the backend until the screen opens, then bring back its measurement and conflict controls."""
    active = active_lane(spec)
    if active.get("stage") and (not spec["oneshot"].get("screen") or active["stage"] in ("measure", "conflict")):
        return active["id"]
    return ""


def displayed(spec: dict) -> dict:
    o = spec["oneshot"]
    if sid := displayed_slice(spec):
        return lane_view(spec, sid)
    if _screen_open(o):
        return {**spec, "oneshot": oneshot_slice.screen_view(spec)}
    return spec


def on_displayed_lane(action):
    """Controls shared by the screen and backend must address the worker whose state they show."""
    @wraps(action)
    def wrapped(repo, *args, **kwargs):
        # The screen view clears active_slice, including an explicitly selected stopped fix.
        spec = spec_of(repo) if oneshot_slice.lane() else raw(repo)
        with oneshot_slice.at(displayed_slice(spec)):
            return action(repo, *args, **kwargs)
    return wrapped


def summary(spec: dict) -> dict:
    shown = displayed(spec)
    out = _summary(shown)
    o = spec["oneshot"]
    if not o.get("active_slice") and not out.get("active_slice") and _screen_open(o):
        out["worktree"] = shown.get("worktree") or ""
        if SCREEN_FIELDS:
            out.update(SCREEN_FIELDS(shown))
    return out


def _summary(spec: dict) -> dict:
    o = spec["oneshot"]
    asked = o["stage"] == "spec" and (o.get("talk") or [{}])[-1].get("role") == "agent"
    out = {"repo": spec["repo"], "run": o.get("run"), "stage": o["stage"], "working": o.get("working"), "stopped": o.get("stopped"),
           "kind": kind_of(o), "kinds": kinds_of(o),
           "waits": not o.get("working") and not o.get("stopped") and (o["stage"] in WAITS or asked)}
    if o.get("slices"):
        active = active_lane(spec)
        out.update(active_slice=active.get("id", ""), slice_stopped=bool(active.get("stopped")))
    for hook in SUMMARIES:
        out = hook(spec, out)
    return out


@router.get("/api/oneshot-specs")
def listing() -> dict:
    """Every run past S1, the rail's rows: its stage, and whether it waits for the owner."""

    found = []
    for run in oneshot.runs():
        if not run.get("deleting") and run.get("spec") and (spec := specs.load(run["spec"]["repo"], oneshot.BRANCH)) and "oneshot" in spec:
            found.append(summary(spec))
    return {"specs": found}


def recorded(path: str) -> bool:
    """A worktree a run's spec records: readable whatever project maintenance has selected, so the oneshot
    window reads another project's run after a restart (`work.known`)."""

    return any(run.get("spec") and (spec := specs.load(run["spec"]["repo"], oneshot.BRANCH))
               and (spec.get("worktree") == path or oneshot_slice.current(spec).get("worktree") == path)
               for run in oneshot.runs())


work.READABLE.append(recorded)


def view(spec: dict) -> dict:
    return _view(displayed(spec))


def _project_lane(lane: dict) -> dict:
    keys = ("id", "title", "walking_skeleton", "depends_on", "modules", "requirements", "verify", "tests",
            "contract", "status", "stage", "working", "stopped", "superseded_by", "resume_slice", "slice", "revision")
    out = {k: lane[k] for k in keys if k in lane}
    for name, fields in (("pr", ("number", "url")), ("review", ("verdict",))):
        if isinstance(value := lane.get(name), dict):
            out[name] = {k: value[k] for k in fields if k in value}
    return out


def _project_screen(out: dict) -> None:
    """Keep the active screen's controls and any outstanding measurement posting error."""

    o = out["oneshot"]
    if design := o.get("design"):
        o["design"] = {k: design[k] for k in ("outside", "slices") if k in design}
    if o["stage"] in ("build-front", "critique", "phone", "pc", "r3", "pr", "done") and o.get("front"):
        tokens = o["front"].get("tokens") or {}
        o["front"] = {"tokens": {"palettes": tokens.get("palettes") or []}}
    if measure := out.get("measure"):
        error = (measure.get("runs") or [{}])[-1].get("comment_error")
        out["measure"] = {"runs": [{"comment_error": error}] if error else []}


def _project_run(record: dict) -> dict:
    o = record.copy()
    if "spend" in o:
        o["spend"] = oneshot.ledger(o["spend"])
    for key in ("slices", "fixes"):
        if o.get(key):
            o[key] = [_project_lane(lane) for lane in o[key]]
    o.pop("measures", None)
    o.pop("told", None)
    o.pop("auto_repin_context", None)
    o.pop("proposal_card", None)
    if isinstance(turn := o.get("inflight"), dict) and "seen" in turn:
        o["inflight"] = {k: v for k, v in turn.items() if k != "seen"}
    return o


def _view(spec: dict) -> dict:
    # All view contributors still read the full record. Only the response carries these summaries.
    o = _project_run(spec["oneshot"])
    # `worktree`: where the run's work turns go, so the screen follows them live as maintenance does.
    out = {"repo": spec["repo"], "oneshot": o, "requirements": spec.get("requirements") or [],
           "worktree": spec.get("worktree") or "", **_summary(spec)}
    if o.get("source_exclusions"):
        try:
            exclusions.design(o, out["requirements"], o.get("design") or {}, o.get("glossary") or [])
        except ValueError as exc:
            out["exclusion_conflict"] = str(exc)
    if o.get("design") and o["stage"] == "r1":
        out["sheet"] = sheet.sheet(spec)
        out["items"] = sheet.decidable(o["design"], spec.get("requirements") or [])
        out["brief"] = brief.shown(spec)
    out["dev_lock"] = oneshot_dev_lock.status(spec)
    for more in VIEWS:
        out.update(more(spec))
    if o["stage"] != "r1" and any(n["kind"] == "secret" for n in out.get("needs", [])):
        # Giving a declared secret later still requires the current R1 source.
        out["brief"] = {"source": brief.source(brief.snapshot(spec))}
    if o["stage"] in oneshot_slice.SCREEN_STAGES:
        _project_screen(out)
    return out


def idle(o: dict, stage: str) -> None:
    supported(o)
    if held(o):   # at or past its kind's stop, with the stop saved or lost: nothing past S2 runs in this version
        raise HTTPException(409, "이 실행의 다음 단계는 다음 버전에서 이어진다")
    if o.get("stage") != stage or o.get("working") or o.get("stopped"):
        raise HTTPException(409, f"지금 할 수 없다 — {o.get('stage')}{' 진행 중' if o.get('working') else ''}")


@router.get("/api/oneshot/spec/{repo}")
def status(repo: str, request: Request = None):
    result = _status(repo)
    if request is None:   # direct Python callers
        return result
    body = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    etag = f'"{hashlib.sha256(body).hexdigest()[:24]}"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)


def _status(repo: str) -> dict:
    """The run's view. For a sliced record this read is also where an owner's own merge of a slice PR is noticed
    and recorded (`merge.how = "human"`) — `oneshot_merge.reconcile` reads GitHub only for a slice waiting on it."""

    spec = spec_of(repo)
    if (spec.get("oneshot") or {}).get("slices"):
        for watch in WATCHERS:
            watch(repo)
        spec = displayed(raw(repo))
    result = _view(spec)
    measure = result.get("measure") or {}
    if result["stage"] == "measure" and measure.get("next") == "review" and not result.get("working"):
        for resume in CONTINUE:
            if resume(repo, idle_only=True):
                return view(raw(repo))
    # A slice's initial head can be a tests-only checkpoint without a measurement plan.
    part = oneshot_slice.current(spec)
    gate = part.get("gate") if isinstance(part.get("gate"), dict) else {}
    head = spec["oneshot"].get("built_head")
    if PIPELINE and head and (not part or gate.get("passed") and gate.get("head") == head):
        PIPELINE.ensure(spec, head, measure.get("plan") if measure.get("head") == head else None)
    return result


@router.post("/api/oneshot/spec/{repo}/say")
def say(repo: str, body: Say, request: Request = None) -> dict:
    text = body.text.strip()
    oneshot_owner_files.local_only(request, text)
    if not text or len(text) > MAX_TALK:
        raise HTTPException(400, f"답을 1–{MAX_TALK}자로 적어라")
    with oneshot._lock:
        o = spec_of(repo)["oneshot"]
        idle(o, "spec")
        start(repo, "talk", talk=[*(o.get("talk") or []), oneshot_owner_files.said(text, store(repo).folder)])
    return view(spec_of(repo))


class Exclusions(BaseModel):
    run: str
    terms: list[str]


@router.post("/api/oneshot/spec/{repo}/exclusions")
def exclude(repo: str, body: Exclusions) -> dict:
    """An owner-only, additive decision on the run. Never restart work or interpret model output here."""
    with oneshot._lock, oneshot_slice.at(oneshot_slice.SCREEN):
        spec_of(repo)  # validate the repository name before reading the shared record
        o = raw(repo)["oneshot"]
        lanes = [o, o.get("screen") or {}, *(o.get("slices") or []), *(o.get("fixes") or [])]
        if not body.run or body.run != o.get("run") or any(x.get("working") or x.get("inflight") for x in lanes):
            raise HTTPException(409, "현재 원샷을 확인하고 실행이 멈춘 뒤 등록해 주세요.")
        try:
            new = exclusions.added(o, body.terms)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        decision = {"ts": time.time(), "terms": new, "env": sorted(exclusions.credentials(o, new))}
        rows = [*(o.get("source_exclusions") or []), decision]
        saved(repo, oneshot={"source_exclusions": rows, "auto_merge": None})
    return view(raw(repo))


class Build(BaseModel):
    part: str
    choice: str
    tools: list


@router.post("/api/oneshot/spec/{repo}/build")
def confirm_build(repo: str, body: Build) -> dict:
    """The owner confirms a PC app's build part as the stack offers it: that choice and its tools, each setup
    included. Only this confirms it (`unanswered`); the next S2 turn then writes it `confirmed`."""

    with oneshot._lock:
        o = spec_of(repo)["oneshot"]
        idle(o, "spec")
        talk = o.get("talk") or []
        if talk and talk[-1]["role"] == "agent" and talk[-1].get("choices"):   # never taken as that question's answer
            raise HTTPException(409, "아직 답하지 않은 질문이 있다 — 그 질문에 먼저 답하라")
        offered = next((s for s in o.get("stack") or [] if s["part"] == body.part and tooled(s["part"], kinds_of(o))),
                       None)
        if not offered or offered["status"] == "confirmed" or not same(
                {"choice": offered["choice"], "tools": offered.get("tools")}, {"choice": body.choice, "tools": body.tools}):
            raise HTTPException(409, "확정하려는 빌드와 도구가 지금 제시된 것과 다르다 — 화면을 새로 고쳐라")
        names = ", ".join(t["name"] for t in offered["tools"])   # the saved offer, never the request's copy
        start(repo, "talk", confirmed_build={"choice": offered["choice"], "tools": offered["tools"]}, talk=[
            *talk, {"role": "owner", "text": f"빌드를 이대로 확정한다: {offered['choice']} — 도구 {names}",
                    "ts": time.time()}])
    return view(spec_of(repo))


@router.post("/api/oneshot/spec/{repo}/r1")
def decide(repo: str, body: Decisions) -> dict:
    """Every item on the sheet, folded or not, decided at once: approve, or edit with a comment. On the brief,
    each confirmation line is decided and `rest` approves the others (`oneshot_brief.reduced`). Either way the
    submission names the gate it was made on, its `source`."""

    with oneshot._lock:
        spec = spec_of(repo)
        o = spec["oneshot"]
        idle(o, "r1")
        if body.slice_merge is None:   # nothing else fills it in: `모두 승인 (N)` and `rest` never send it
            raise HTTPException(400, "조각 계획과 백엔드 조각 자동 머지 허가(`slice_merge`)를 함께 보내라 — "
                                     "이 실행의 백엔드 조각 PR 만 그것으로 자동 머지된다")
        items = sheet.decidable(o["design"], spec.get("requirements") or [])
        given, briefed = on_brief(spec, "r1", items, body)
        decisions, comments = decided(items, o["r1"]["decisions"], given)
        if comments:   # an edit round carries no authorization: the re-shown sheet asks for it again
            reach = sorted(sheet.dependents(o["design"], spec.get("requirements") or [], set(comments)))
            start(repo, "redesign", comments, reach, r1={**o["r1"], "decisions": decisions,
                  "pending_edit": {"comments": comments, "reach": reach}},
                  reading=read(o, "r1", body.reading, comments, briefed))
            return view(spec_of(repo))
        from . import oneshot_calls, oneshot_needs   # they import this module
        try:
            exclusions.design(o, spec.get("requirements") or [], o["design"], o.get("glossary") or [])
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        if why := oneshot_needs.unready(spec) or oneshot_calls.held(o["design"]):   # plan 11: no stand-in, no shared name
            raise HTTPException(409, why)
        round_ = o["r1"]["round"]
        now = time.time()
        grant = ({"auto_merge": {"run": o.get("run"), "r1_round": round_, "at": now}} if body.slice_merge else
                 {"slice_merge": {"run": o.get("run"), "r1_round": round_, "auto_merge": False, "at": now}})
        clean_r1 = {k: v for k, v in o["r1"].items() if k != "pending_edit"}
        saved(repo, oneshot={"r1": {**clean_r1, "decisions": decisions},
                             "reading": read(o, "r1", body.reading, (), briefed), **grant})
        approved(repo)
    from . import oneshot_build   # it imports this module
    after = spec_of(repo)["oneshot"]
    if after["stage"] == "tests" and not after.get("stopped"):   # outside the lock: the turn takes the worktree's hold
        oneshot_build.begin(repo)
    elif after["stage"] == "slices" and not after.get("stopped"):
        oneshot_build.begin_slice(repo)
    return view(spec_of(repo))


class Resume(BaseModel):
    confirm_ready: StrictBool = False
    handoff_id: float | None = None


@router.post("/api/oneshot/spec/{repo}/resume")
def resume(repo: str, body: Resume | None = None) -> dict:
    from . import oneshot_build
    oneshot_build.unstuck(repo)   # a turn gone without clearing its marks never holds `[재개]`
    with oneshot._lock:
        spec = spec_of(repo)
    return resume_run(repo, body, spec)


def _resume_slice(repo: str, body: Resume | None, spec: dict, expected: dict | None, build, automatic=False):
    """A stopped slice resumed in its own lane through its slice store; `None` when no slice is the stopped lane.
    The stored record is read, never a screen lane's view: the screen lane leaves `active_slice` empty."""

    if oneshot_slice.lane():
        return None   # already in a lane: the recursive call resumes that lane's own record
    raw_spec = raw(repo)
    o = raw_spec.get("oneshot") or {}
    sid = o.get("active_slice") or ""
    if not sid or (o.get("stopped") and o.get("screen")) or not (oneshot_slice.find(raw_spec, sid) or {}).get("stopped"):
        return None
    if o.get("stopped") and not o.get("screen"):
        with oneshot_slice.at(""):
            saved(repo, oneshot={"stopped": None})
    with oneshot_slice.at(sid):
        if build.retry_fix(repo, oneshot_slice.find(raw_spec, sid)):
            return view(raw(repo))
        return resume_run(repo, body, spec_of(repo), expected=expected, automatic=automatic)


def _merge_back(repo: str, o: dict) -> dict:
    """A `merging` slice a lost reply left goes back to `review`, so the gate reads GitHub again."""

    if o["stage"] == "merging" and o.get("stopped"):
        return saved(repo, oneshot={"stage": "review"})["oneshot"]
    return o


def _resumed_stage(repo: str, o: dict, fields: dict) -> tuple[dict | None, str | None]:
    """The stage a resumed turn is at: a sheet put back or its next worker started (`view` returned), or the stage
    name to go on with (a work turn's checks resume, and `review` has its own)."""

    stage = turn_stage(o)
    if stage not in (*RUNNING, *TURNS, *SHEETS, "review", "board"):
        raise HTTPException(409, f"`{o['stage']}` 단계는 다음 단계에서 이어진다")
    if stage in SHEETS or stage == "board":
        resumed = saved(repo, oneshot={**fields, "stopped": None})
        # A parked sheet has no next worker to pick up a refused rewrite.
        if (o.get("pending_answer") or {}).get("role") == "design" and oneshot.diverted(store(repo), stage):
            return view(spec_of(repo)), stage
        return view(resumed), stage
    if o["stage"] in RUNNING:
        start(repo, RUNNING[o["stage"]], **fields)
        return view(spec_of(repo)), stage
    return None, stage


def _screen_head(repo: str, spec: dict, o: dict) -> tuple[dict, dict]:
    """On resume, refresh the screen and redesign heads independently before retrying approval."""

    if not ((o.get("screen") or o.get("redesign_head")) and o.get("stage") in oneshot_slice.SCREEN_STAGES
            and spec.get("worktree")):
        return spec, o
    head = specs.sh(["git", "rev-parse", "HEAD"], Path(spec["worktree"]), 30).stdout.strip()
    if not head:
        return spec, o
    updates = {}
    if o.get("screen") and head != (o["screen"].get("head") or ""):
        updates["screen"] = {**o["screen"], "head": head}
    if o.get("redesign_head") and head != o["redesign_head"]:
        updates["redesign_head"] = head
    if not updates:
        return spec, o
    fresh = saved(repo, oneshot=updates)
    return fresh, fresh["oneshot"]


def _check_direct_resume(repo: str, o: dict) -> None:
    if o.get("inflight") or held(o) or (o.get("desktop_build") and not standing(repo, o["desktop_build"])):
        raise HTTPException(409, "진행 중인 턴이나 현재 빌드 상태를 확인한 뒤 다시 시도하세요.")
    if turn_stage(o) not in (*RUNNING, *TURNS, *SHEETS, "review", "board"):
        raise HTTPException(409, "지금은 이 단계를 재개할 수 없습니다.")


def _resume_review_fields(o: dict, fields: dict, review_mod) -> tuple[bool, dict]:
    if o.get("defects_pending"):
        last = review_mod.standing(o)
        fields.update(stage="build", fix="review" if last else None)
        if review_mod.capped(o):
            fields["refused"] = 0
        return False, {**o, **fields}
    if not review_mod.capped(o):
        return True, o
    fields.update(stage="build", refused=0, fix="review")
    return False, {**o, **fields}


def verify_queue(spec: dict) -> str:
    try:
        gpu_queue.check_storage(gpu_profile.ROOT)
    except (gpu_queue.Refused, OSError, ValueError) as error:
        raise HTTPException(409, f"GPU 큐의 실행 기록을 교체하거나 정리하지 못했습니다. {error}") from error
    return "Queue storage checked. Rerun the current stage's checks on the current HEAD before claiming success."


def _check_handoff(spec, body, confirm):
    o = spec["oneshot"]
    if confirm and (o["stopped"]["reason"] != "maintenance" or
                    body.handoff_id is not None and body.handoff_id != o["stopped"].get("handoff_id")):
        raise HTTPException(409, "유지보수 요청이 바뀌었습니다. 다시 확인하세요.")
    if o["stopped"].get("reason") == "maintenance":
        try:
            exclusions.active_design(spec)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None


def resume_run(repo: str, body: Resume | None, spec: dict, *, expected: dict | None = None, automatic=False) -> dict:
    """For direct application, spec includes the proposed approval and expected is the unchanged record.
    A stopped slice is resumed in its own lane through its slice store; a stopped run, the screen lane as today."""

    from . import oneshot_build, oneshot_stuck
    if (answer := _resume_slice(repo, body, spec, expected, oneshot_build, automatic)) is not None:
        return answer
    with oneshot._lock:
        o = spec["oneshot"]
        supported(o)
        if not o.get("stopped") or o.get("working"):
            raise HTTPException(409, "멈춘 단계가 아니다")
        from . import oneshot_reference_result as terminal
        if o["stopped"].get("reason") in ("result_kept", "design_input"):
            return view(spec)
        confirm = bool(body and body.confirm_ready)
        if expected is not None:
            _check_direct_resume(repo, o)
        _check_handoff(spec, body, confirm)
    maintenance = oneshot_stuck.maintenance_handoff(spec, confirm)   # never hold the shared lock during a probe
    with oneshot._lock:
        if (expected or spec) != spec_of(repo):
            raise HTTPException(409, "재개 확인 중 실행 상태가 바뀌었습니다. 다시 확인하세요.")
        if expected is None and (oneshot_stuck.proposal(spec) or {}).get("blocks_resume"):
            raise HTTPException(409, "같은 빌드 지시가 반복됩니다. 제안을 적용하거나 수정 지시를 입력하세요.")
        if expected is None:
            o = waiting(repo, o)
        if not oneshot_stop_policy.can_resume(o["stopped"]):
            raise HTTPException(409, oneshot_stop_policy.block_message(o["stopped"]))
        thread = oneshot._workers.get(store(repo).key)
        if (settle := brief.orphaned(o)) and not (thread and thread.is_alive()):   # no turn left to charge it
            o = saved(repo, oneshot=settle)["oneshot"]
        if o.get("inflight"):   # its `Turn.finish` has not run: the next turn would lose that turn's charge
            raise HTTPException(409, "앞 턴의 비용을 아직 매기는 중이다 — 잠시 뒤 다시 하라")
        if oneshot_stuck.approved_measurement_restart(spec) and not o.get("defects_pending"):
            from . import oneshot_measure
            current, plan, _ = oneshot_measure.measuring(repo)
            oneshot_measure.launch(repo, current, plan, restart=True)
            return view(spec_of(repo))
        if closed := _terminal_close(repo, spec, terminal):
            return closed
        if fixtures := oneshot_stuck.approved_fixture_transition(spec):
            from . import oneshot_tell
            return oneshot_tell.take(repo, fixtures, contract=True, fixtures_only=True)
        fields = oneshot_stuck.approval_fields(o) if expected is not None else {}
        if not automatic:
            fields.update(oneshot_convergence.restart(o))
        if approved := oneshot_stuck.approved_plan_commit(spec):
            oneshot_build.integrate_plan(spec, approved)
            fields["plan_commit"] = approved
            maintenance = ""   # Verify the exact commit without asking a builder to edit it again.
        state = oneshot_stuck.maintenance_state(spec)
        if confirm or state.get("can_check"):
            confirmation = {"target": state["target"], "handoff_id": state["handoff_id"], "ts": time.time()}
            fields["maintenance_confirmations"] = [*(o.get("maintenance_confirmations") or []), confirmation]
        spec, o = _screen_head(repo, spec, o)
        o = _merge_back(repo, o)   # a lost reply while merging: the gate reads GitHub again
        started, stage = _resumed_stage(repo, o, fields)
        if started is not None:
            return started
        if o["stage"] == "review" and (o.get("stopped") or {}).get("reason") == "merge":
            # The isolated gate stopped: the gate runs again from its first read, nothing retried in between.
            saved(repo, oneshot={"stopped": None, "working": None})
            oneshot_build.merge_allowed(repo)
            return view(spec_of(repo))
        if o["stage"] == "review":   # a worker, started under the lock like the stages above
            from . import oneshot_review   # it imports this module
            rerun, o = _resume_review_fields(o, fields, oneshot_review)
            if rerun:
                if fields:
                    saved(repo, oneshot=fields)
                oneshot_review.resume(repo)
                return view(spec_of(repo))
        lane = oneshot_slice.lane()
        if not automatic and expected is None and not maintenance and (returned := oneshot_build.pin_edit_return(spec)):
            o, fields = returned
            lane = o["id"]
            spec = lane_view(raw(repo), lane)
        handoff = progress.resume_handoff(o, oneshot_build.resume_mask(spec))
        with oneshot_slice.at(lane):
            saved(repo, oneshot={**fields, "working": turn_stage(o), "stopped": None})   # reserve before dispatch
    with oneshot_slice.at(lane):
        _dispatch_resume(repo, o, oneshot_build, automatic, maintenance, handoff)
        return view(spec_of(repo))


def _dispatch_resume(repo: str, o: dict, build, automatic: bool, maintenance: str, handoff) -> None:
    try:
        if automatic:
            build.resume(repo, automatic=True)
        elif maintenance:
            build.resume(repo, maintenance=maintenance)
        else:
            # Legacy dispatch callbacks accept only the repo. Never retry a turn that raised while starting.
            try:
                inspect.signature(build.resume).bind(repo, handoff=handoff)
            except TypeError:
                build.resume(repo)
            else:
                build.resume(repo, handoff=handoff)
    except BaseException:
        # Only undo our reservation. A started turn or a newer stop owns its own outcome.
        with oneshot._lock:
            current = spec_of(repo)["oneshot"]
            if not current.get("inflight") and current.get("working") == turn_stage(o) and not current.get("stopped"):
                saved(repo, oneshot={"working": None, "stopped": o["stopped"]})
        raise
