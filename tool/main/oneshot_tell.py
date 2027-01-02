"""The owner speaks to a run while it is built: any time from the approved design to the end, the build agent's
own turn included. `docs/plans/oneshot/14-owner-speaks-mid-build.md` is the design.

A word said while a build turn runs goes into that turn at once (`work.steer`'s path). Every word also waits in
`tell_pending` until the next thing the run would start: a turn (`oneshot_build.send`) or a stage's worker
(`oneshot.start_worker`), both asking `oneshot.diverted` first. There the run turns aside into `retell`: the model
that wrote the design rewrites what the words change, a requirement, a component, the model a part runs, and keeps
the rest; the design files are committed; and the build carries on from the code it has, through the tests of what
changed, the build, the measurement and the review. Nothing starts over, and nothing waits for a second approval:
the words are the owner's own.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import requirement_fidelity as fidelity
from common import errorlog

from . import oneshot_convergence as convergence
from . import oneshot_omm_triage as triage
from .oneshot_slice import current_defects, defect_is_active, design_cutoff  # noqa: F401
from . import oneshot, oneshot_build, oneshot_sheet as sheet, oneshot_slice, oneshot_spec, oneshot_stop_policy, runtime, work
from .oneshot_contract import classified, proposed_binding, unclassified
from .oneshot_profile import STAGE_ORDER
from .oneshot_ui_text import SCREEN_SCOPE
from .oneshot_tell_prompt import (
    COMPACT_INDEX_BYTES as COMPACT_INDEX_BYTES, COMPACT_ITEMS_BYTES as COMPACT_ITEMS_BYTES,
    COMPACT_PROMPT_BYTES as COMPACT_PROMPT_BYTES, REMOVED as REMOVED, rewrite_prompt as rewrite_prompt, review_input,
)
from .query import _lock as work_lock, hold

router = APIRouter()
MAX_TELL = 4000
MAX_ASKED = 40000   # the questions a work-log answer carries, with every option and preview the owner saw
MAX_HISTORY = 48000   # recent context; the committed design and persisted audit keep older decisions
# From the first build turn to the owner's last round (R3): before it the design talk and R1 take the owner's
# words, after it the pull request is published. Words said by then and still waiting turn the run back first.
OPEN = STAGE_ORDER[STAGE_ORDER.index("tests"):STAGE_ORDER.index("pr")]
# While the screens are designed with the owner (R2 and what leads to it) the words wait for the frontend build.
WAIT = STAGE_ORDER[STAGE_ORDER.index("split"):STAGE_ORDER.index("build-front")]
FRONT = STAGE_ORDER[STAGE_ORDER.index("build-front"):]
# Stages a run rests at with no worker, waiting for the owner: the measurement, the conflicts, the rounds, R3.
PARKED = ("measure", "conflict", "phone", "pc", "r3")
HARD = tuple(sorted(oneshot_stop_policy.HARD_STOPS))
MAINTENANCE = oneshot_stop_policy.GUIDANCE["maintenance"]
STEERED = ("The owner says this to you now, while you work, in their own words:\n\n{text}\n\nAct on it in this "
           "turn. Where it changes a requirement or the design (a behaviour, a component, the model a part runs), "
           "build toward what they said rather than the design you were given: when this turn ends the server "
           "has the design rewritten from their words, and the contract tests follow it.")
SAW = ("The owner ran the program and says this to you now, while you work, in their own words:\n\n{text}\n\nIt is a "
       "defect they observed, not a change to the design. Find its cause in the code and fix it in this turn.")
BUILDS = ("build", "build-front")   # the turns that change the program's code: a defect is fixed in one


# Every work turn: the owner can speak into it, and the decisions only they can make are asked, not guessed.
OWNER = ("\n\nThe owner watches this turn and can speak into it; what they say comes in as their own words, and it "
         "governs where it differs from the design. When a decision is the owner's to make (two requirements pull "
         "apart, or the design leaves a choice open that changes what they get), ask them with your question tool, "
         "the recommendation first with what each option costs, and carry on with their answer. "
         "For a missing or rejected API key, name the declared secret ID and environment variable and direct the "
         "owner to the run's API key controls (measurement inputs on the measurement sheet). Never ask for the "
         "value in chat or assume a product-local key updates the server. Commit the measurement plan with the "
         "secret input before asking for it. A replacement needs no design change.\n")
AGAIN = ("The owner changed the design while it was being built, and the design files are committed again. The "
         "contract tests and the application already exist. Change the contract tests the changed items touch, and "
         "every other contract test the current design or the owner's words below contradict: no test may still "
         "assert a flow the design replaced, and no two tests may demand opposite things, since the build cannot "
         "pass the gate then. Add the new planned ones, keep every other test as it is, and leave the application's "
         "code alone: the build "
         "turn after you changes it. This time a planned test may pass already, since the code exists: where the "
         "instructions below say every planned test must fail now, read that as every planned test must run, "
         "unskipped. Close with the same block as before, naming every contract file.\n\n")


def with_slice(o: dict, word: dict) -> dict:
    """`word` marked with the slice it was said for, when the run has an active slice: a sliced run's turns read
    their own slice's words only."""

    return {**word, "slice": o["active_slice"]} if o.get("active_slice") else word


def _current_defect_records(o: dict) -> list[dict]:
    sid = o.get("active_slice") or ""
    cutoff = design_cutoff(o)
    pending = {(w.get("ts"), w["text"]): w for w in o.get("defects_pending") or [] if isinstance(w, dict) and w.get("text")}
    pending_keys = set(pending)
    out: list[dict] = []
    for w in o.get("told") or []:
        if not isinstance(w, dict) or not w.get("defect") or (sid and w.get("slice") != sid):
            continue
        key = (w.get("ts"), w.get("text"))
        if defect_is_active(o, w, cutoff, pending_keys):
            item = w if isinstance(w.get("brief"), dict) else (pending.get(key) or w)
            out.append(item)
    return out


def active_defect_brief(o: dict) -> dict | None:
    """The audit copy of a triage brief outlives the defect and its first successful measurement."""
    last = o.get("last_defect_brief")
    if not isinstance(last, dict) or not isinstance(last.get("brief"), dict):
        return None
    brief = last["brief"]
    pending = o.get("defects_pending") or []
    raw = last.get("raw") or []
    for w in [*pending, *_current_defect_records(o)]:
        if o.get("active_slice") and w.get("slice") and w["slice"] != o["active_slice"]:
            continue
        # Older pending briefs without raw words can supply context only, never a measurement gap.
        legacy = not raw and "measure_gap" not in brief and w in pending
        if w.get("brief") != brief and (w.get("brief") or not legacy and w.get("text") not in raw):
            continue
        if (w.get("diagnosis") and not w["diagnosis"].get("ambiguous")
                or oneshot_slice._defect_resolved_by_measure(o, w.get("ts") or last.get("ts"))):
            continue
        return brief
    return None


def active_measure_gap(o: dict) -> dict | None:
    gap = (active_defect_brief(o) or {}).get("measure_gap")
    return gap if isinstance(gap, dict) and gap else None


def retell_history(o: dict) -> tuple[list[dict], list[str]]:
    """Select relevant owner decisions before the history limit, keeping stable audit references."""
    mine = oneshot_slice.owns(o)
    recent, refs = [], []
    for i, entry in enumerate(o.get("retold") or []):
        if entry.get("scope") == "maintenance" or not oneshot_spec.exclusions.current(o, entry):
            continue
        changed = entry.get("changed") or []
        if mine is not None and ((entry.get("slice") and entry["slice"] != o["active_slice"])
                                 or (changed and mine.isdisjoint(changed))):
            refs.append(f"retold[{i}]")
        else:
            recent.append(entry)
    return recent, refs


def told(o: dict, text: str) -> str:
    """A work turn's `text` with what the owner said during the build, which the design now follows, and the line
    that they watch and can be asked. The defects are the active slice's own: a defect another slice's build turn
    carries is no defect of this one."""

    from . import oneshot_defect_triage, oneshot_harness

    minimal = oneshot_harness.profile(o, "build")["prose_scaffolding"] == "minimal"
    history_cap = 4000 if minimal else MAX_HISTORY
    max_retold = 1 if minimal else 3
    words = []
    recent, refs = retell_history(o)
    if refs:
        text += "\nOther slices' decisions in the run audit history: " + ", ".join(refs) + ".\n"
    for r in reversed(recent[-max_retold:]):
        previous = r.get("said") or r.get("words") or []
        if len(json.dumps([*previous, *words], ensure_ascii=False, indent=2)) > history_cap:
            if minimal and not words and previous:
                compact_prev = [
                    (p[:1200].rstrip() + "…" if isinstance(p, str) and len(p) > 1200 else p)
                    for p in previous[-2:]
                ]
                if len(json.dumps(compact_prev, ensure_ascii=False, indent=2)) <= history_cap:
                    words = compact_prev
            break
        words = [*previous, *words]
    seen = current_defects(o)
    briefs = oneshot_defect_triage.format_briefs(_current_defect_records(o), active_gap=active_measure_gap(o) or {}) if seen else ""
    return text + ("\n\nDuring the build the owner said this, in their own words, and the design was rewritten to "
                   f"follow it (recent entries only; docs/design/ is the current contract and older entries remain "
                   f"in the run's audit history):\n\n{json.dumps(words, ensure_ascii=False, indent=2)}\n" if words else "") + (
        "\n\nDuring the build the owner ran the program and reported these defects, in their own words, oldest "
        "first. They change no design: fix each one that still shows, and say in your report what you changed for "
        f"it:\n\n{json.dumps(seen, ensure_ascii=False, indent=2)}\n" if seen else "") + briefs + OWNER


def tests_told(o: dict, text: str) -> str:
    """The tests turn's: after a design changed mid-build, the tests and the code exist already. The changed items
    are the active slice's own, so a turn is never sent to another slice's tests. The pinned commit is the active
    slice's own too: a slice without one yet is its first tests-first turn, never a retell."""

    pinned = oneshot_slice.reading({"oneshot": o}).get("tests_head") or ""
    changed = ((retell_history(o)[0] or [{}])[-1].get("changed") or []) if pinned else []
    mine = oneshot_slice.owns(o)
    if mine is not None:
        changed = [i for i in changed if str(i) in mine]
    return told(o, (AGAIN if pinned else "") + (
        f"The design items that changed: {', '.join(changed)}.\n\n" if changed else "") + text)


def next_build(spec: dict) -> str:
    """The build turn's text for the stage the run is at: the backend's, or the frontend's after a design the
    owner changed past it."""

    if spec["oneshot"]["stage"] == "build-front":
        from . import oneshot_front_build   # it imports `oneshot_build`, which imports this module late
        return oneshot_front_build.build_front_text(spec)   # told of the owner there, as every frontend build is
    if spec["oneshot"]["stage"] == "build" and spec["oneshot"].get("fix") == "review":
        return oneshot_build.review_module().build_turn(spec)
    return oneshot_build.build_text(spec)


class Option(BaseModel):
    label: str
    note: str = ""
    preview: str = ""   # a schema, a layout or a file tree the option shows: it can be what was chosen


class Asked(BaseModel):
    """A question the build agent asked in its work log, as the owner saw it, with the answer they gave."""

    header: str = ""
    question: str
    options: list[Option] = []
    answer: str
    picked: list[int] | None = None   # the options chosen, by index (labels can collide); None: the owner typed it

    def shown(self) -> dict:
        """As the agents read it: each option marked when the owner chose it."""

        return {**self.model_dump(exclude={"options", "picked"}), "typed": self.picked is None, "options": [
            {**o.model_dump(), "chosen": i in (self.picked or [])} for i, o in enumerate(self.options)]}


class Tell(BaseModel):
    text: str
    asked: list[Asked] = []   # the words answer these: the design model never saw them
    turn: str = ""   # the work-log turn whose question they answer
    defect: bool = False   # a fault the owner saw in the program: to the build agent, never through the design model


@router.post("/api/oneshot/spec/{repo}/tell")
@oneshot_spec.on_displayed_lane
def tell(repo: str, body: Tell) -> dict:
    text = body.text.strip()
    if not text or len(text) > MAX_TELL:
        raise HTTPException(400, f"말은 1–{MAX_TELL}자로 적는다")
    asked = [a.shown() for a in body.asked]
    if len(json.dumps(asked, ensure_ascii=False)) > MAX_ASKED:   # bounded on its own: the answer keeps its budget
        raise HTTPException(400, f"답한 질문은 {MAX_ASKED}자까지 싣는다")
    if body.defect:
        if asked:
            raise HTTPException(400, "질문에 답하는 말은 결함 보고가 아니다 — 설계에 대한 말로 보낸다")
        return reported(repo, text)
    return take(repo, text, asked, body.turn)


def _clear_confirm(o: dict, transition: dict) -> dict:
    if o.get("req_confirm") or o.get("req_confirm_grant"):
        return {**transition, "req_confirm": None, "req_confirm_grant": None}
    return transition


def _automatic(repo, text, contract, fixtures_only, binding, plan_only, fields):
    """Persist the audit, budget and both views of this word in one write. Never start while the tree is busy."""
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        if o["stage"] not in OPEN or o.get("stopped") or o.get("tell_pending") or not fields:
            raise ValueError("다른 결정이 대기 중이어서 자동 변경을 적용하지 않았습니다.")
        fields = dict(fields)
        audit = fields.pop("escalation")
        said = with_slice(o, {"text": text, "stage": o["stage"], "ts": time.time(), "auto_approved": True})
        word = {**said, "contract": contract, "fixtures_only": fixtures_only, "binding": binding, "plan_only": plan_only}
        return oneshot_spec.saved(repo, escalations=[*(spec.get("escalations") or []), audit], oneshot={
            **fields, "working": None, "stopped": None, "tell_pending": [word],
            "told": [*(o.get("told") or []), {**said, "into_turn": False}]})


def _check_answer(o, stop, turn):
    if stop.get("reason") == "asked":
        key, current, valid = "answers", turn, turn == stop.get("turn")
    elif stop.get("reason") == "design_input":
        key, current = "review_key", stop.get("review_key")
        valid = not turn or turn == current
    else:
        valid = False
    if not valid:
        raise HTTPException(409, "지금 답할 질문이 아니다 — 지금 요청한 입력에 답하라")
    if any(w.get("asked") and w.get(key) == current for w in o.get("tell_pending") or []):
        raise HTTPException(409, "이 질문의 답은 이미 받았다 — 설계에 반영되는 중이다")


def take(repo: str, text: str, asked: list[dict] = (), turn: str = "", contract: bool = False,
         fixtures_only: bool = False, binding: dict | list[dict] | None = None, plan_only: bool = False,
         auto_approved: bool = False, auto_meta: dict | None = None, decision: bool = False) -> dict:
    """A design word, checked by its caller. `contract`: the word changes contract tests the design may not name
    (a higher model's proposal the owner applied), so its rewrite always has the tests turn (`rewritten`)."""

    if auto_approved:
        return _automatic(repo, text, contract, fixtures_only, binding, plan_only, auto_meta)
    asked = list(asked)
    oneshot_build.unstuck(repo)   # a turn gone without clearing its marks never parks the answer
    with oneshot._lock:   # held through the start, so two requests never both find the run idle
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        oneshot_spec.supported(o)
        transition = {"proposal_card": None, "co_evolution_budget": None}
        if (o.get("stopped") or {}).get("reason") == "maintenance":
            from . import oneshot_stuck
            if not fixtures_only or text != oneshot_stuck.approved_fixture_transition(spec):
                raise HTTPException(409, oneshot_stop_policy.block_message(o.get("stopped")))
            transition["stopped"] = {**o["stopped"], "reason": "restart"}
        elif not oneshot_stop_policy.can_tell_design(o.get("stopped")):
            raise HTTPException(409, oneshot_stop_policy.block_message(o.get("stopped")))
        if o.get("stage") not in OPEN:
            raise HTTPException(409, "설계를 승인한 뒤부터 주인 화면 회차(R3)까지 구현 에이전트에게 말할 수 있다")
        stage = o["stage"]
        # A word belongs to the slice it was said for: a sliced run's turns read their own slice's words only.
        said, stop = with_slice(o, {"text": text, "ts": time.time(), "stage": stage, "into_turn": False}), o.get("stopped") or {}
        if asked:
            _check_answer(o, stop, turn)
        word = with_slice(o, {
            "text": text, "stage": stage, "ts": said["ts"], **({"asked": asked} if asked else {}),
            **({"contract": True} if contract else {}), **({"fixtures_only": True} if fixtures_only else {}),
            **({"binding": binding} if binding else {}), **({"plan_only": True} if plan_only else {}),
            # said to a run stopped on its question: the answer (naming that turn), which `answered` hands on
            **({"answers": stop.get("turn") or True} if stop.get("reason") == "asked" else {})})   # as it lets go
        if stop.get("reason") == "design_input":
            word["review_key"] = stop["review_key"]
            word["asked"] = asked or [{"question": stop["detail"], "answer": text}]
            if asked and stop.get("detail"):
                word["context"] = stop["detail"]
            word["contract"] = True
        spec = oneshot_spec.saved(repo, oneshot={**_clear_confirm(o, transition),
                                                 "told": [*(o.get("told") or []), said],
                                                 "tell_pending": [*(o.get("tell_pending") or []), word]})
        o = spec["oneshot"]
        if (cut := _cuts.get(repo)) is not None and word in taken(o):   # a rewrite runs: it begins again with this
            cut.set()
        if steered(spec, text, asked):   # a save that fails never leaves the turn told and the design not
            try:   # accepted and heard either way: only the mark may be missing, never a second copy on a retry
                spec = oneshot_spec.saved(repo, oneshot={"told": [*o["told"][:-1], {**said, "into_turn": True}]})
                o = spec["oneshot"]
            except Exception as exc:
                errorlog.record("tell-heard", exc, repo=repo)
        if o.get("working") == "measure":   # the build goes back to work at once: the measurement stops
            from . import oneshot_measure   # it imports this module's neighbours
            if halt := oneshot_measure.HALTS.get(repo):
                halt.told = True   # the measurement hands the words on rather than stopping (`oneshot_measure`)
                halt.flag()   # under the shared lock: nothing here waits on a launch's resume
        # Only a parked run takes the words in now. Anywhere else a step is between its turns, and its next start
        # meets them (`diverted`); a run that parks with words waiting shows them, and `[지금 반영]` takes them in.
        if due(o) and not parked(spec, decision=decision):
            start(oneshot_spec.store(repo))
        elif word.get("answers") or word.get("contract") or plan_only:
            _waiting[str(spec["worktree"])] = repo
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


@router.post("/api/oneshot/spec/{repo}/tell/apply")
@oneshot_spec.on_displayed_lane
def apply(repo: str) -> dict:
    """`[지금 반영]`: words a parked run holds, taken in now."""

    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        oneshot_spec.supported(spec["oneshot"])
        if not due(spec["oneshot"]):
            raise HTTPException(409, "지금 반영할 말이 없다 — 화면 설계 중에 한 말은 프런트엔드 빌드에서 반영된다")
        if why := parked(spec):
            raise HTTPException(409, why)
        start(oneshot_spec.store(repo))
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


def _awaiting_manual_merge(spec: dict) -> bool:
    """A reviewed slice or revision resting in `review` with its PR published, waiting for a human merge."""

    o = spec["oneshot"]
    if o.get("stage") != "review" or o.get("stopped") or o.get("working") or o.get("inflight"):
        return False
    s = oneshot_slice.current(spec)
    if not s or s.get("stopped") or s.get("working") or s.get("inflight") or s.get("merge"):
        return False
    return bool((s.get("pr") or {}).get("number")) and (s.get("review") or {}).get("verdict") == "approve"


def parked(spec: dict, *, decision=False) -> str:
    """"" when the run rests with nothing running and nothing about to: stopped with a stop the owner may resume,
    resting at a screen that waits for the owner, or waiting for a manual slice/revision PR merge; otherwise why
    the words wait for the run's next start."""

    o = spec["oneshot"]
    if o.get("working") or o.get("inflight") or any(Path(k) == Path(spec["worktree"]) for k in list(work._busy)):
        return "구현 에이전트가 일하는 중이다 — 다음 단계가 시작될 때 반영된다"
    if (o.get("stopped") or {}).get("reason") in HARD:
        return oneshot_stop_policy.block_message(o.get("stopped"))
    if decision or o.get("stopped") or o.get("stage") in PARKED or _awaiting_manual_merge(spec):
        return ""
    return "다음 단계가 시작될 때 반영된다"


def taken(o: dict) -> list[dict]:
    """The waiting words a rewrite takes in now. Words said while the screens are designed with the owner wait for
    the frontend build, across any backend rewrite before it; every other word is taken at once (a backend
    review's, which the screens must not be designed past, included)."""

    return [w for w in o.get("tell_pending") or [] if w["stage"] not in WAIT or o.get("stage") in FRONT]


def due(o: dict) -> bool:
    return o.get("stage") != "done" and not o.get("fix_merge") and bool(taken(o))


_claimed: dict[str, dict] = {}   # repo -> the rewrite's tree and the hold `start` took for it, from its start to its end


def start(store: oneshot.Store, held=None, *, upgrade=False) -> None:
    """`retell` started under `oneshot._lock`, holding the worktree from this moment: no release, queued order or
    other turn takes it between the start and the worker (`retell` takes over the hold). `held` is a hold the
    caller hands on (`oneshot_build.send`). A rewrite already running is left as it is. A tree another turn holds,
    or a start that fails (the server going down, a save that cannot be written), gives the hold back and stops the
    run with its reason, so no `working` is left without a worker and no hold without its turn; `[지금 반영]` or
    `[재개]` tries again."""

    repo = store.key.removeprefix("spec:").split(":", 1)[0]
    try:
        tree = None if store.get().get("working") == "retell" else str(Path(oneshot_spec.spec_of(repo)["worktree"]))
    except BaseException:
        if held:
            held()
        raise
    if tree is None:   # a rewrite already running
        if held:
            held()
        return
    try:
        _claimed[repo] = {"tree": tree, "held": held or hold(work._busy, work_lock, tree, "작업트리를 다른 턴이 쓰고 있다",
                                                             kind="turn")}
    except HTTPException:
        store.stop("block", "다른 턴이 작업트리를 쓰고 있어 주인의 말을 아직 반영하지 못했다 — 그 턴이 끝나면 [지금 반영]")
        return
    try:
        if upgrade:
            oneshot_spec.start(repo, "retell", True)
        else:
            oneshot_spec.start(repo, "retell")
    except BaseException as exc:
        if (claim := _claimed.pop(repo, None)) and claim["held"]:
            claim["held"]()
        if getattr(exc, "status_code", None) != 409:
            store.stop("restart" if runtime.stopping.is_set() else "block", str(getattr(exc, "detail", exc)))


def answered(store: oneshot.Store) -> bool:
    """A turn that stopped let go: an answer to its question (`asked`), or a proposal the owner applied on the stop
    it escalated to (`oneshot_stuck.apply`), given while it was still closing, which found the run busy and only
    queued, goes in now. Words said before the question wait for its answer, and any other stop waits for
    `[지금 반영]`. True while the word still waits, held again by another turn."""

    with oneshot._lock:
        spec = oneshot_spec.spec_of(store.key.removeprefix("spec:").split(":", 1)[0])
        o = spec["oneshot"]
        stop, words = (o.get("stopped") or {}).get("reason"), taken(o)
        if not (stop == "asked" and any(w.get("answers") for w in words)
                or stop and stop not in HARD and any(w.get("contract") or w.get("plan_only") for w in words)):
            return False
        if parked(spec):
            return True
        start(store)
        return False


_waiting: dict[str, str] = {}   # worktree -> repo: an answer that found the tree held by another turn


def freed(path: Path) -> bool:
    """`work.dispatch`: a turn let `path` go, whoever's it was; an answer that found it held goes in now. Kept for
    the next release while another turn holds the tree again. True while a rewrite has claimed the tree, from its
    start until its follow-up holds it or stops, so the worktree's own queue waits for it (`work.dispatch`)."""

    try:
        with oneshot._lock:   # `tell` registers under it, so a release between its check and its entry is never missed
            if (key := next((k for k in list(_waiting) if Path(k) == Path(path)), None)) is not None:
                repo = _waiting[key]
                lane = oneshot_build.lane_of(oneshot_spec.raw(repo), path)
                with oneshot_slice.at(lane):
                    still = answered(oneshot_spec.store(repo))
                if not still:
                    del _waiting[key]
            return any(c["tree"] and Path(c["tree"]) == Path(path) for c in _claimed.values())
    except Exception as exc:   # the worktree's own queue still goes on
        errorlog.record("tell-freed", exc, path=str(path))
        return False


def queued_fix(store: oneshot.Store) -> bool:
    """A locked handoff reserves the fix here. Its worker can then provision without the caller's lock."""
    repo = store.key.split(":")[1]
    if not (then := oneshot_build.pending_fix(repo)):
        return False
    fix = oneshot_slice.current(oneshot_spec.raw(repo))
    if fix.get("working") != "cut":
        return then()   # an ambiguous legacy report has already stopped the slice
    with oneshot_slice.at(fix["id"]):
        oneshot.start_worker(oneshot_spec.store(repo), "cut", then, (), {})
    return True


def handoff(store: oneshot.Store) -> bool:
    """A stage that held the worktree passes the run to the rewrite once it let the tree go, or, with only defects
    waiting, to their repair: true when either took it, so the instruction queued for the worktree waits for that
    turn (`oneshot_review.holding`)."""

    with oneshot._lock:
        if queued_fix(store):
            return True
        if due(o := store.get()) or not o.get("defects_pending"):
            start(store)
            return store.get().get("working") == "retell"
        then = mend(store.key.removeprefix("spec:").split(":", 1)[0])
    then()
    return True


def reported_structured(repo, case, save, background):
    return reported(repo, case["symptom"], case=case, save=save, background=background)


def reported(repo: str, text: str, *, case=None, save=None, background=None) -> dict:
    """A defect the owner saw in the program, which changes no design: never through the design model. Said into
    the build turn that runs; a measurement running stops and hands it on; a run resting at the measurement starts
    its repair now; anywhere else it waits for the next build turn. Every build turn after carries it (`told`)."""

    receipt = {}

    def details():
        if case is None:
            return {}
        save()
        return oneshot_build.feedback_fields(case)

    def change(spec: dict):
        from . import oneshot_measure

        o = spec["oneshot"]
        try:
            if then := oneshot_build.owner_fix(repo, text, details):
                from_here = oneshot_slice.current(oneshot_spec.raw(repo))
                receipt["action"] = "upstream_fix_started" if from_here.get("resume_slice") else "upstream_fix_queued"
                if from_here.get("working") == "measure":
                    halt_measurement(oneshot_measure.HALTS.get(repo))
                return then
        except (ValueError, OSError) as exc:
            raise HTTPException(409, str(exc)) from exc
        said = with_slice(o, {"text": text, "ts": time.time(), "stage": o["stage"], "into_turn": False, "defect": True})
        said.update(details())
        fields = {"told": [*(o.get("told") or []), said],
                  "defects_pending": [*(o.get("defects_pending") or []), said]}
        fields["dev_ui_repair"] = {"source": "dev_ui", "chapter_id": case.get("chapter_id")} if case is not None else None
        o = oneshot_spec.saved(repo, oneshot=fields)["oneshot"]
        if o.get("working") in BUILDS and steered(spec, text, defect=True):   # a build turn fixes it now
            try:
                heard = {"told": [*o["told"][:-1], {**said, "into_turn": True}],
                         "defects_pending": o["defects_pending"][:-1]}
                flight = o.get("inflight") or {}
                if trial := flight.get("experiment"):
                    # Only successful steering binds this candidate to the new defect.
                    from . import oneshot_rrsi
                    stage = trial["stage"]
                    if trial["scope"] == oneshot_rrsi.scope(spec["oneshot"], stage):
                        updated = oneshot_rrsi.scope({**o, **heard}, stage)
                        heard["inflight"] = {**flight, "experiment": {**trial, "scope": updated}}
                oneshot_spec.saved(repo, oneshot=heard)
            except Exception as exc:   # heard either way: the next build turn only carries it once more
                errorlog.record("tell-heard", exc, repo=repo)
        elif o.get("working") == "measure":   # the measurement stops and hands the run to the repair (`handoff`)
            halt_measurement(oneshot_measure.HALTS.get(repo))
        else:
            return repaired(repo, spec)
    result = defects(repo, change, background)
    return result | receipt if background is not None else result


def halt_measurement(halt):
    if halt:
        halt.told = True
        halt.flag()


@router.post("/api/oneshot/spec/{repo}/tell/defects")
@oneshot_spec.on_displayed_lane
def as_defects(repo: str) -> dict:
    """`[결함 보고로 돌리기]`: the words waiting for the design were a defect the owner saw, sent before the kinds were
    told apart: out of the design's queue, reported as `reported` reports them. An answer to the agent's question
    stays, being about the design; a rewrite running keeps its words."""

    def change(spec: dict):
        o = spec["oneshot"]
        if o.get("working") == "retell":
            raise HTTPException(409, "설계 모델이 이 말을 반영하는 중이다 — 끝나거나 멈춘 뒤 돌린다")
        pending = o.get("tell_pending") or []
        words = [w for w in pending if not w.get("asked") and "answers" not in w and not w.get("review_key")]
        if not words:
            raise HTTPException(409, "결함 보고로 돌릴 말이 없다 — 질문에 답한 말은 설계에 반영된다")
        keys = {(w["ts"], w["text"]) for w in words}
        oneshot_spec.saved(repo, oneshot={
            "tell_pending": [w for w in pending if w not in words],
            "defects_pending": [*(o.get("defects_pending") or []), *({**w, "defect": True} for w in words)],
            "told": [{**w, "defect": True} if (w["ts"], w["text"]) in keys else w for w in o.get("told") or []]})
        return repaired(repo, spec)
    return defects(repo, change)


def defects(repo: str, change, background=None) -> dict:
    """`change(spec)` run under `oneshot._lock` on a run the owner may speak to; the repair turn it may return
    starts once the lock is let go, taking the tree itself."""

    oneshot_build.unstuck(repo)   # a turn gone without clearing its marks never parks the defect
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        oneshot_spec.supported(spec["oneshot"])
        if not oneshot_stop_policy.can_tell_defect(spec["oneshot"].get("stopped")):
            raise HTTPException(409, oneshot_stop_policy.block_message(spec["oneshot"].get("stopped")))
        if spec["oneshot"].get("stage") not in OPEN:
            raise HTTPException(409, "설계를 승인한 뒤부터 주인 화면 회차(R3)까지 구현 에이전트에게 말할 수 있다")
        then = change(spec)
    if background is not None:
        if then:
            from contextvars import copy_context
            background.add_task(copy_context().run, then)
        return {}
    if then:
        then()
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


def repaired(repo: str, spec: dict):
    """A run resting at the measurement, on an ordinary stop, or waiting for a manual slice/revision PR merge
    repairs the defects at once; anywhere else the next build turn carries them."""

    o = spec["oneshot"]
    if o.get("stage") == "measure" and not parked(spec):
        return mend(repo)
    if (o.get("stopped") or _awaiting_manual_merge(spec)) and not parked(spec) \
            and o.get("stage") in ("build", "review", "build-front"):
        return mend_stopped(repo, spec)
    return None


def _dispatch_mend_stopped(repo: str, spec: dict):
    """Under `oneshot._lock`: transition an ordinary stopped run (`build`, `review`, `build-front`) directly into
    a repair turn carrying both the reported defects and any standing review findings."""

    review = oneshot_build.review_module()
    o, stage = spec["oneshot"], spec["oneshot"]["stage"]
    if stage == "build-front":
        oneshot_spec.saved(repo, oneshot={"working": "build-front", "stopped": None, "attempts": 0})
        return lambda: (oneshot_build.send(repo, "build-front", next_build(oneshot_spec.spec_of(repo))), True)[1]
    if stage == "build":
        oneshot_spec.saved(repo, oneshot={"working": "build", "stopped": None, "attempts": 0})
        return lambda: (oneshot_build.send(repo, "build", review.build_turn(oneshot_spec.spec_of(repo))), True)[1]
    last = review.standing(o)
    fields: dict = {"stage": "build", "working": "build", "stopped": None, "attempts": 0,
                    "fix": "review" if last else None}
    if review.capped(o):
        fields["refused"] = 0
    oneshot_spec.saved(repo, oneshot=fields)
    return lambda: (oneshot_build.send(repo, "build", review.build_turn(oneshot_spec.spec_of(repo))), True)[1]


def _dispatch_mend(repo: str):
    """Under `oneshot._lock`: the build turn that repairs the defects the owner reported, at the measurement, as a
    failed measurement's repair is (`oneshot_measure.repair`); the next measurement follows its build check."""

    from . import oneshot_measure   # it imports this module's neighbours
    spec = oneshot_spec.saved(repo, oneshot={"fix": "measure", "attempts": 0, "working": "build", "stopped": None})
    text = oneshot_measure.fixing(spec) or oneshot_measure.cut_text(spec) + oneshot_build.build_text(spec)
    return lambda: (oneshot_build.send(repo, "build", text), True)[1]


def dispatch_mended(repo: str, followup: str = "measure"):
    """Phase 1 of post-triage dispatch: write `working=build` under lock and return the post-release send callable."""
    with oneshot._lock:
        if followup == "measure":
            return _dispatch_mend(repo)
        return _dispatch_mend_stopped(repo, oneshot_spec.spec_of(repo))


def mend_stopped(repo: str, spec: dict):
    """Under `oneshot._lock`: route ordinary-user defect reports through read-only spec triage first when eligible."""
    from . import oneshot_defect_triage
    latest = oneshot_spec.spec_of(repo)
    if oneshot_defect_triage.eligible(latest):
        oneshot_spec.saved(repo, oneshot={"working": "triage", "stopped": None})
        return lambda: oneshot_defect_triage.begin(repo, followup="stopped")
    return _dispatch_mend_stopped(repo, spec)


def mend(repo: str):
    """Under `oneshot._lock`: route measurement-stage defect reports through read-only spec triage first when eligible."""
    from . import oneshot_defect_triage
    spec = oneshot_spec.spec_of(repo)
    if oneshot_defect_triage.eligible(spec):
        oneshot_spec.saved(repo, oneshot={"fix": "measure", "working": "triage", "stopped": None})
        return lambda: oneshot_defect_triage.begin(repo, followup="measure")
    return _dispatch_mend(repo)


def spoken(word: dict) -> str | dict:
    """A waiting word as an agent reads it: a work-log answer with the questions it answers (`Asked`)."""

    if not word.get("asked"):
        return word["text"]
    return {"said": word["text"], "answering": word["asked"], **({"context": word["context"]} if word.get("context") else {})}


def steered(spec: dict, text: str, asked: list | None = None, defect: bool = False) -> bool:
    """`text` said into the build agent's running oneshot turn, as a person's steer is; false when none runs."""

    try:
        run = work.attached(spec["worktree"])
    except HTTPException:
        return False
    if not isinstance(run, oneshot_build.Turn) or run.repo != spec["repo"]:
        return False
    with run.wake:
        if defect:
            text += triage.pipeline_context(spec, max_bytes=8000) + triage.instructions(spec)
        said = spoken({"text": text, "asked": asked})
        if run.done or not run.chat.steer((SAW if defect else STEERED).format(
                text=said if isinstance(said, str) else json.dumps(said, ensure_ascii=False, indent=2))):
            return False
        run.put({"kind": "said", "text": text, "meta": {}, "session_id": run.chat.id, "parent_id": run.chat.parent_id})
    return True


def diverted(store: oneshot.Store, what: str) -> bool:
    """Before a spec run starts `what`: with the owner's words waiting, the run rewrites its design first."""

    if what == "retell" or not store.key.startswith("spec:"):
        return False
    then = None
    lane_id = getattr(store, "lane", "") or oneshot_slice.lane()
    with oneshot._lock:   # the check and the start as one step
        o = store.get()
        if o.get("fix_merge"):
            return False
        if o.get("paused"):
            return True
        if o.get("active_slice") and o.get("defects_pending") and queued_fix(store):
            return True
        if o.get("working") == "retell":   # a rewrite took the run: it sends the next step itself
            return True
        if not due(o):
            from . import oneshot_defect_triage
            if promoted := oneshot_defect_triage.promote_pending_brief(store, o):
                o = promoted
        if due(o):
            start(store)
            return True
        if what == "review" and o.get("defects_pending") and o.get("working") in (None, "", "review") \
                and not oneshot_stop_policy.is_decision_required(o.get("stopped")):
            repo = store.key.removeprefix("spec:").split(":", 1)[0]
            with oneshot_slice.at(lane_id):
                then = mend_stopped(repo, oneshot_spec.spec_of(repo))
        else:
            return False
    if callable(then):
        with oneshot_slice.at(lane_id):
            then()
    return True


def authored(store: oneshot.Store) -> oneshot.Store:
    """`store` as the design turn reads it: the model and effort that wrote the design, whatever the window's
    model is now (`oneshot.role_config` reads a run's pinned `models`)."""

    if not (author := store.get().get("design_author")):
        return store
    group = oneshot.GROUPS["design"]
    return oneshot.Store(store.key, lambda: {**store.get(), "models": {**(store.get().get("models") or {}), group: {
        "model": author.get("model") or "", "effort": author.get("effort") or ""}}}, store.put, store.state,
        store.folder, store.active)


def upgrade_review(spec: dict) -> bool:
    """Use the design worker's normal tree reservation, without inventing a message from the owner."""
    if not unclassified(spec):
        return False
    with oneshot._lock:
        start(oneshot_spec.store(spec["repo"]), upgrade=True)
    return True


def _clear_retell(store):
    """Release this worker's state without giving up its tree reservation."""
    with oneshot._lock:
        if store.get().get("working") == "retell":
            store.put(working=None)


def _upgrade(spec, store, cut):
    repo, o, tree = spec["repo"], spec["oneshot"], Path(spec["worktree"])
    missing = unclassified(spec)
    before = oneshot_build.head(tree)
    if due(o):
        return oneshot.CUT
    first = o["stage"] == "tests"
    if not missing or not before or oneshot_build.uncommitted(tree) or (not first and oneshot_build.pinned(tree, o)):
        # Unfinished edits belong to the interrupted build. Never retire or repin them.
        _clear_retell(store)  # otherwise send mistakes this handoff for a concurrent rewrite
        return o["stage"], oneshot_build.tests_text(spec) if first else next_build(spec)
    system = ("Classify the existing contract tests by inspecting the real implementation and fixtures. "
              "Return only a fenced oneshot-execution JSON object mapping each supplied test ID to review "
              "or full. Choose review for fast deterministic local checks of production logic. Use full "
              "for after_measure, live services, GPU work, rendering, packaging and uncertain cases. "
              "Do not modify files or run the suite.")
    text = json.dumps({"head": before, "tests": missing, "contract": o.get("contract") or []}, ensure_ascii=False)
    design = oneshot.turned(authored(store), "design", system, text,
                            "oneshot-execution", lambda value: classified(o["design"], missing, value),
                            tree, halt=cut)
    if design is None or design is oneshot.CUT:
        return design
    if before != oneshot_build.head(tree) or oneshot_build.uncommitted(tree):
        store.stop("block", "실행 방식을 확인하는 동안 작업트리가 바뀌었습니다. 변경을 확인하고 재개하세요.")
        return None
    if cut.is_set() or due(store.get()):
        return oneshot.CUT
    # The worker holds this tree. A word arriving during commit is taken by send before the next turn.
    candidate = {**spec, "oneshot": {**o, "design": design}}
    head = oneshot_spec.design_committed(repo, "Classify existing contract tests for review and full verification", candidate)
    if not head:
        return None
    repin = not first and oneshot_build._needs_review_runner(candidate)
    stage = "tests" if repin else o["stage"]
    saved = oneshot_spec.saved(repo, oneshot={"design": design, "design_head": head, "stage": stage,
                                             "review_upgrade": head if repin else None, "working": None})
    return stage, oneshot_build.tests_text(saved) if stage == "tests" else next_build(saved)


def _upgrade_or_rewrite(repo, store):
    cut = _cuts[repo] = threading.Event()
    try:
        result = _upgrade(oneshot_spec.spec_of(repo), store, cut)
    finally:
        if _cuts.get(repo) is cut:
            del _cuts[repo]
    return rewritten(repo) if result is oneshot.CUT else result


def retell(repo: str, upgrade=False) -> None:
    """The design rewritten from the owner's words by the model that wrote it, and the build carried on. The worktree
    is held through the design turn, its commit and the save, as a work turn holds it, so no other turn writes it."""

    with oneshot._lock:   # the hold `start` took; the claim stands until this ends, so no queued order slips in
        claim = _claimed.setdefault(repo, {"tree": None, "held": None})
        reserved, claim["held"] = claim["held"], None
    try:
        store, tree = oneshot_spec.store(repo), str(Path(oneshot_spec.spec_of(repo)["worktree"]))
        claim["tree"] = tree
        try:
            release, reserved = reserved or hold(work._busy, work_lock, tree, "작업트리를 다른 턴이 쓰고 있다",
                                                 kind="turn"), None
        except HTTPException:   # another turn has it: the run stops parked, so `[지금 반영]` or `[재개]` tries again
            with oneshot._lock:
                if store.get().get("working") == "retell":
                    store.stop("block", "다른 턴이 작업트리를 쓰고 있어 주인의 말을 아직 반영하지 못했다 — 그 턴이 끝나면 [지금 반영]")
            return
        try:
            sent = _upgrade_or_rewrite(repo, store) if upgrade else rewritten(repo)
            if oneshot_spec.pause_worker(store):
                sent = None
        except BaseException:
            release()
            raise
        if sent:   # the hold goes on to the follow-up, or to the next rewrite: no turn comes between
            oneshot_build.send(repo, *sent, held=release)
        else:
            release()
    finally:   # the next turn holds the tree now, or nothing does and an order queued for it meanwhile goes
        if reserved:
            reserved()
        with oneshot._lock:   # a rewrite started from the follow-up has a claim of its own
            if _claimed.get(repo) is claim:
                del _claimed[repo]
        if claim["tree"]:
            work.dispatch(Path(claim["tree"]), SimpleNamespace(halt=runtime.stopping, turn=""))


_cuts: dict[str, threading.Event] = {}   # repo -> the running rewrite's turn, which a word `tell` takes in cuts


def check_removed(out: dict, gone: list[str]) -> None:
    if not gone:
        return
    dangling = [f"{block} {item['id']} → {dep}" for block, items in out.items() for item in items
                for dep in item.get("depends_on") or [] if dep in gone]
    if dangling:
        raise ValueError(f"`{REMOVED}`로 삭제한 항목이 `depends_on`에 남았다 — {', '.join(dangling)}. "
                         "표 길이 때문에 합쳤다면 기존 항목과 참조를 그대로 두고 필요한 항목만 추가한다.")


def rewrite_blocks(kind) -> str:
    """Blocks `by_change` accepts during a mid-build rewrite (never `oneshot-slices`)."""
    return f"{sheet.item_blocks(kind)},oneshot-spec,{REMOVED}"


def _removed_ids(o: dict, found: dict, reqs: list[dict]) -> list[str]:
    if sheet.SLICE_BLOCK in found:
        raise ValueError(
            f"조각 계획(`{sheet.SLICE_BLOCK}`)은 빌드 중 바꿀 수 없다 — 바뀌는 설계 항목만 내거나, "
            f"바뀔 게 없으면 `{REMOVED}` 를 `[]` 로 낸다"
        )
    gone = found.get(REMOVED, [])
    if not isinstance(gone, list) or not all(isinstance(i, str) for i in gone):
        raise ValueError(f"`{REMOVED}` 는 지울 id 의 목록이다")
    if unknown := [i for i in gone if i not in sheet.every(o["design"], reqs)]:
        raise ValueError(f"`{REMOVED}` 에 지금 설계에 없는 id 가 있다: {', '.join(unknown)}")
    return gone


def by_change(spec: dict, found: dict, kind) -> dict:
    """A rewrite's answer, which carries only what changes, as the full blocks a design turn checks. Each item it
    gives replaces the stored item with its id or is added after the rest; each id in `oneshot-removed` goes;
    every other item stays exactly as stored. Requirements likewise, in `oneshot-spec` (its glossary, when given,
    whole). A design too large to write out whole in one answer still takes the owner's words (2026-12-03)."""

    o, reqs = spec["oneshot"], spec.get("requirements") or []
    gone = _removed_ids(o, found, reqs)
    named = {block for block, _, _ in sheet.table(kind).values()} | {"oneshot-spec", REMOVED}
    if not named & set(found):   # an answer that wrote nothing is no answer, never "nothing changes"
        raise ValueError(f"설계 블록이 하나도 없다 — 바뀌는 게 없으면 빈 `{REMOVED}` 블록([])만 낸다")

    def merged(old: list[dict], given, block: str) -> list[dict]:
        if not isinstance(given, list) or not all(isinstance(i, dict) and isinstance(i.get("id"), str) for i in given):
            raise ValueError(f"`{block}` 는 바뀌거나 새로 생긴 항목의 목록이다")
        new = {i["id"]: i for i in given}
        if len(new) != len(given):
            raise ValueError(f"`{block}`: 같은 id 를 두 번 냈다")
        if both := sorted(set(new) & set(gone)):
            raise ValueError(f"`{block}`: 바꾸면서 지웠다 — {', '.join(both)}")
        for item in old:
            if block == "oneshot-tests" and o.get("revision") and item["id"] in new:
                # Retain established coverage on a rewritten test. An entirely replaced case
                # (same ID, new name) still needs an eligible owner in the remaining plan.
                proposed = new[item["id"]]
                deps = proposed.get("depends_on")
                if proposed.get("test_name") == item.get("test_name") and isinstance(deps, list):
                    modules = {m["id"] for m in o["design"].get("modules", [])}
                    kept = [m for m in item.get("depends_on", []) if m in modules and m not in deps]
                    if kept:
                        new[item["id"]] = {**proposed, "depends_on": [*deps, *kept]}
            if ("after_measure" in item or "execution" in item) and item["id"] in new:
                replacement = dict(new[item["id"]])
                for key in ("execution", "after_measure"):
                    if key in item:
                        replacement.setdefault(key, item[key])
                if "after_measure" in replacement and replacement["after_measure"] is None:
                    del replacement["after_measure"]
                new[item["id"]] = replacement
        return [new.pop(i["id"], i) for i in old if i["id"] not in gone] + list(new.values())

    out = {block: merged(o["design"].get(name) or [], found.get(block, []), block)
           for name, (block, _, _) in sheet.table(kind).items()}
    fidelity.test_invariants(o, out["oneshot-tests"])
    check_removed(out, gone)
    if "oneshot-spec" in found or any(r["id"] in gone for r in reqs):
        value = found.get("oneshot-spec", {})   # a block given is checked as given: `null` or `{}` is no answer
        if not isinstance(value, dict) or "oneshot-spec" in found and not {"requirements", "glossary"} & set(value):
            raise ValueError("`oneshot-spec` 는 `requirements` 나 `glossary` 를 가진 객체다")
        out["oneshot-spec"] = {"requirements": merged(reqs, value.get("requirements", []), "oneshot-spec"),
                               "glossary": value["glossary"] if "glossary" in value else o.get("glossary") or []}
    return out


def rewrite_system(kind, o: dict) -> str:
    system = oneshot_spec.design_prompt(kind) + (
        "\nPreserve existing endpoints and their callers when adding operations. There is no endpoint "
        "limit. Before removing any ID, update all references including unchanged tests and flows. "
        "When correcting an unnecessary merge, return [] for oneshot-removed and replace each affected "
        "delta block with just the requested changes, keeping all additions."
        "\nFor each rewritten requirement include id, text, and status (confirmed, assumed, undecided, "
        "or not_applicable). Only mark confirmed when the owner said so. The server assigns source."
        "\nDo not output an oneshot-slices block during a mid-build rewrite; active slice boundaries stay fixed.")
    if o.get("revision"):
        # The supplied checkout is a draft. Its files can omit active obligations, including
        # a withdrawn provider on a different slice. The server still owns the accepted design.
        from . import oneshot_exclusions as exclusions

        blocked = exclusions.restricted(o)
        affected = [item["id"] for rows in o["design"].values() if isinstance(rows, list)
                    for item in rows if isinstance(item, dict) and "id" in item
                    and exclusions.hit(blocked, json.dumps({k: v for k, v in item.items() if k != "rejected"},
                                                          ensure_ascii=False))]
        system += ("\nThe checkout is an unverified draft, even its design files. The saved design still "
                   f"references retired sources in {affected}. Update every affected row even if the draft "
                   "already removed it. Retire excluded glossary terms; keep other owner terms. "
                   "Keep each test's existing module dependencies unless the owner requests a reassignment. "
                   "Do not paraphrase unaffected requirements or postconditions.")
    if o["stage"] in FRONT or o.get("retell_to") == "build-front":
        system += "\n" + SCREEN_SCOPE
    return system


def bind(spec: dict, pending: list, made: dict, store):
    """The approved measurement bindings pinned on the design's tests: the design, or None after a stop."""

    for w in pending:
        bindings = w.get("binding") or []
        for approved in [bindings] if isinstance(bindings, dict) else bindings:
            try:
                test, bound = proposed_binding(spec, {"test": approved["test"], "episode": approved["episode"]})
                if approved != {"test": test, **bound} or not any(t["id"] == test for t in made["tests"]):
                    raise ValueError("승인된 실측 검사와 현재 고정 검사가 달라졌습니다")
            except ValueError as exc:
                store.stop("block", str(exc))
                return None
            made = {**made, "tests": [{**t, "after_measure": bound} if t["id"] == test else t for t in made["tests"]]}
    return made


def _retire_orphan_work(spec: dict, folder: Path, stage: str, moved: list[str], pending: list[dict], entry: dict) -> None:
    """Purge uncommitted pre-retell orphan edits before a design change starts `tests`, leaving fixtures-only alone."""
    if stage != "tests" or not moved or all(w.get("fixtures_only") for w in pending):
        return
    if purged := oneshot_spec.retire_orphan_work(spec, folder):
        entry["orphan_purged"] = purged


def _fixture_start(spec, stage, pending):
    o = spec["oneshot"]
    base, work_before = None, None
    if stage == "tests" and o.get("tests_head") and all(w.get("fixtures_only") for w in pending):
        tree = Path(spec["worktree"])
        base = oneshot_build.head(tree)
        if base:
            work_before = oneshot_build.fixture_work(tree, oneshot_build._real_changed(tree, base), o.get("contract") or [])
    return base, work_before


def _rewrite_budget(pending, entry):
    if all(w.get("review_key") and not w.get("asked") for w in pending):
        return convergence.progress.clear_progress()
    if any(not w.get("auto_approved") for w in pending):
        return {**convergence.reset_budget(), "co_evolution_budget": None, "auto_repin_context": None}
    entry["auto_approved"] = True
    return {}


def rewritten(repo: str) -> tuple[str, str] | None:
    """`retell`'s rewrite: the stage and text of the turn that follows, or `None` when it stopped or had nothing.
    A word said while its design turn runs ends that turn, and the turn starts again with every word said by then:
    the owner's word goes into this design, never the next one."""

    while True:
        # Registered before the run is read: a word saved before it is read here, one saved after it cuts the turn.
        cut = _cuts[repo] = threading.Event()
        try:
            spec = oneshot_spec.spec_of(repo)
            o, reqs = spec["oneshot"], spec.get("requirements") or []
            pending = taken(o)
            store, kind = oneshot_spec.store(repo), oneshot_spec.kinds_of(o)
            if not pending:   # nothing to take in: only this worker's own mark is let go
                _clear_retell(store)
                return None
            words, said = [w["text"] for w in pending], [spoken(w) for w in pending]
            if all(w.get("fixtures_only") or w.get("binding") or w.get("plan_only") for w in pending):
                found = (o["design"], reqs, o.get("glossary") or [], [])
                break
            review = any(w.get("review_key") for w in pending)
            answered_review = all(w.get("review_key") and w.get("asked") for w in pending)
            text = rewrite_prompt(spec, said, kind, review=review, answered_review=answered_review)
            names = rewrite_blocks(kind)
            if review:
                names += ",oneshot-input,choices"
            if answered_review:
                names += ",oneshot-plan"
            every = set(sheet.every(o["design"], reqs))

            current_spec = oneshot_spec.with_confirm_grant({**spec, "oneshot": {**o, "tell_pending": pending}}, o, text)

            def check(final, attempt):
                if review:
                    if request := review_input(oneshot_spec.blocks(final), spec=current_spec, answered_review=answered_review, limit=MAX_TELL):
                        return request
                return oneshot_spec.design_turn(final, attempt, current_spec, every,
                                                merge=lambda changes: by_change(current_spec, changes, kind))

            system = oneshot_spec.exclusions.prompt(o) + rewrite_system(kind, o)
            found = oneshot.turned(authored(store), "design", system, text,
                                   names, check, Path(spec["worktree"]), halt=cut, tools=oneshot.WEB_READ_TOOLS)
        finally:
            if _cuts.get(repo) is cut:
                del _cuts[repo]
        if found is not oneshot.CUT:
            break
    if found is None:   # stopped with its reason; the words still wait, so `[재개]` takes them in again
        return None
    disposition = found if isinstance(found, dict) else {}
    made, new_reqs, glossary, _ = (o["design"], reqs, o.get("glossary") or [], []) if disposition else found
    made = bind(spec, pending, made, store)
    if made is None:
        return None
    old, new = sheet.every(o["design"], reqs), sheet.every(made, new_reqs)
    moved = sorted(i for i in {*old, *new} if old.get(i) != new.get(i))
    review = next((w["review_key"] for w in pending if w.get("review_key")), None)
    entry = {"words": words, "said": said, "changed": moved, "ts": time.time(), **({"review_key": review} if review else {})}
    plan = disposition.get("oneshot-plan")
    if plan:
        entry["said"] = [*said, {"design_review_plan": plan}]
        entry["plan"] = plan
    if review and not moved and not plan:
        with oneshot._lock:
            current = store.get()
            store.put(working=None, stopped={"state": o["stage"], "reason": "design_input", "review_key": review,
                      **({"choices": disposition["choices"]} if "choices" in disposition else {}),
                      "detail": disposition.get("oneshot-input") or "기존 근거로 적용할 설계 변경을 찾지 못했습니다. 새 입력이나 변경할 조건을 알려 주세요."},
                      tell_pending=[w for w in current["tell_pending"] if w not in pending],
                      retold=[*(current.get("retold") or []), entry])
        return None
    again, changes = {"attempts": 0, "fix": None, "review_upgrade": None, "dev_ui_repair": None, "measure_fails": 0, "working": None,
                      "req_confirm": None, "req_confirm_grant": None}, {}
    again.update(_rewrite_budget(pending, entry))
    if moved:   # committed before the run's record holds it: a failed commit leaves the record as the files are
        again["evidence_return"] = None   # a new design needs the usual split and owner approvals
        candidate = {**spec, "requirements": new_reqs, "oneshot": {**o, "design": made, "glossary": glossary}}
        if not (head := oneshot_spec.design_committed(repo, "Record the design the owner changed during the build",
                                                      candidate)):
            return None   # stopped with `folder`; the words still wait
        again |= {"design": made, "glossary": glossary, "design_head": head, "review_prep": None}
        changes["requirements"] = new_reqs
        if o.get("revision"):
            again["slices"] = oneshot_build.revised_slices(spec, made)
    # Past the backend, the frontend build takes the words; the backend's is not walked again, nor is it left for a
    # frontend whose tests are being rewritten (`retell_to`). A changed design, or contract tests not committed yet,
    # has the tests turn first, which hands on to that build.
    back = o.get("retell_to") or ("build-front" if o["stage"] in FRONT else "build")
    # A contract word changes pinned tests whether or not the design moved: the build never meets them unchanged.
    contract = any(w.get("contract") for w in pending)
    stage = back if o.get("tests_head") and not moved and not contract and o["stage"] != "tests" else "tests"
    if (plan and o["stage"] != "tests" or all(w.get("plan_only") for w in pending)) and o.get("tests_head"):
        stage = back
    if stage != "tests":
        again["auto_repin_context"] = None
    if stage == "tests" and back == "build-front" and oneshot_build.deferred({"design": made}):
        back = "build"   # repinned evidence assertions need a new backend measurement before returning to the UI
    base, work_before = _fixture_start(spec, stage, pending)
    _retire_orphan_work(spec, store.folder, stage, moved, pending, entry)
    # One save: the design, its requirements and head, the queue and the stage stand or fall together. Only the words
    # taken in leave the queue; one said during the turn, or kept for the frontend build, waits. A result that
    # waited for the owner's verdict no longer stands for what is built next.
    from . import oneshot_measure   # it imports this module's neighbours
    with oneshot._lock:
        now = oneshot_spec.spec_of(repo)
        spec = oneshot_measure.retire(now, "주인의 변경을 반영한다 — 다시 빌드한 뒤 다시 잰다", changes, **again,
            tell_pending=[w for w in now["oneshot"].get("tell_pending") or [] if w not in pending], stage=stage,
            retell_to=back if stage == "tests" else None,
            fixture_from=base, fixture_work=work_before,
            retold=[*(o.get("retold") or []), entry])
    return stage, oneshot_build.tests_text(spec) if stage == "tests" else next_build(spec)


oneshot.DIVERTS.append(diverted)
oneshot_spec.WORKERS["retell"] = retell
work.RELEASED.append(freed)
