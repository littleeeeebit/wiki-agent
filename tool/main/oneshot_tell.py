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
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from common import errorlog

from . import oneshot, oneshot_build, oneshot_sheet as sheet, oneshot_spec, runtime, work
from . import oneshot_convergence
from .oneshot_profile import STAGE_ORDER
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
HARD = ("kind", "rekind", "fake")   # stops `[재개]` refuses (`oneshot_spec.resume`): the owner's words never clear them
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
         "the recommendation first with what each option costs, and carry on with their answer.\n")
AGAIN = ("The owner changed the design while it was being built, and the design files are committed again. The "
         "contract tests and the application already exist. Change the contract tests the changed items touch, and "
         "every other contract test the current design or the owner's words below contradict: no test may still "
         "assert a flow the design replaced, and no two tests may demand opposite things, since the build cannot "
         "pass the gate then. Add the new planned ones, keep every other test as it is, and leave the application's "
         "code alone: the build "
         "turn after you changes it. This time a planned test may pass already, since the code exists: where the "
         "instructions below say every planned test must fail now, read that as every planned test must run, "
         "unskipped. Close with the same block as before, naming every contract file.\n\n")


def told(o: dict, text: str) -> str:
    """A work turn's `text` with what the owner said during the build, which the design now follows, and the line
    that they watch and can be asked."""

    words = []
    recent = [r for r in o.get("retold") or [] if r.get("scope") != "maintenance"][-3:]
    for r in reversed(recent):
        previous = r.get("said") or r.get("words") or []
        if len(json.dumps([*previous, *words], ensure_ascii=False, indent=2)) > MAX_HISTORY:
            break
        words = [*previous, *words]
    seen = [w["text"] for w in o.get("told") or [] if w.get("defect")]   # `reported`: no design changed for these
    return text + ("\n\nDuring the build the owner said this, in their own words, and the design was rewritten to "
                   f"follow it (recent entries only; docs/design/ is the current contract and older entries remain "
                   f"in the run's audit history):\n\n{json.dumps(words, ensure_ascii=False, indent=2)}\n" if words else "") + (
        "\n\nDuring the build the owner ran the program and reported these defects, in their own words, oldest "
        "first. They change no design: fix each one that still shows, and say in your report what you changed for "
        f"it:\n\n{json.dumps(seen, ensure_ascii=False, indent=2)}\n" if seen else "") + OWNER


def tests_told(o: dict, text: str) -> str:
    """The tests turn's: after a design changed mid-build, the tests and the code exist already."""

    changed = ((o.get("retold") or [{}])[-1].get("changed") or []) if o.get("tests_head") else []
    return told(o, (AGAIN if o.get("tests_head") else "") + (
        f"The design items that changed: {', '.join(changed)}.\n\n" if changed else "") + text)


def next_build(spec: dict) -> str:
    """The build turn's text for the stage the run is at: the backend's, or the frontend's after a design the
    owner changed past it."""

    if spec["oneshot"]["stage"] == "build-front":
        from . import oneshot_front_build   # it imports `oneshot_build`, which imports this module late
        return oneshot_front_build.build_front_text(spec)   # told of the owner there, as every frontend build is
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


def take(repo: str, text: str, asked: list[dict] = (), turn: str = "", contract: bool = False,
         fixtures_only: bool = False, binding: dict | None = None, plan_only: bool = False) -> dict:
    """A design word, checked by its caller. `contract`: the word changes contract tests the design may not name
    (a higher model's proposal the owner applied), so its rewrite always has the tests turn (`rewritten`)."""

    asked = list(asked)
    oneshot_build.unstuck(repo)   # a turn gone without clearing its marks never parks the answer
    with oneshot._lock:   # held through the start, so two requests never both find the run idle
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        oneshot_spec.supported(o)
        if (o.get("stopped") or {}).get("reason") == "result_kept":
            raise HTTPException(409, "현재 결과로 종료한 실행입니다.")
        if o.get("stage") not in OPEN:
            raise HTTPException(409, "설계를 승인한 뒤부터 주인 화면 회차(R3)까지 구현 에이전트에게 말할 수 있다")
        stage = o["stage"]
        said, stop = {"text": text, "ts": time.time(), "stage": stage, "into_turn": False}, o.get("stopped") or {}
        if asked and (stop.get("reason") != "asked" or turn != stop.get("turn")):   # never past the question:
            raise HTTPException(409, "지금 답할 질문이 아니다 — 작업 기록의 지금 질문에 답하라")   # answered, or another's
        if asked and any(w.get("asked") and w.get("answers") == turn for w in o.get("tell_pending") or []):
            raise HTTPException(409, "이 질문의 답은 이미 받았다 — 설계에 반영되는 중이다")   # one choice per question
        word = {"text": text, "stage": stage, "ts": said["ts"], **({"asked": asked} if asked else {}),
                **({"contract": True} if contract else {}), **({"fixtures_only": True} if fixtures_only else {}),
                **({"binding": binding} if binding else {}), **({"plan_only": True} if plan_only else {}),
                # said to a run stopped on its question: the answer (naming that turn), which `answered` hands on
                **({"answers": stop.get("turn") or True} if stop.get("reason") == "asked" else {})}   # as it lets go
        if stop.get("reason") == "design_input":
            word["review_key"] = stop["review_key"]
            word["asked"] = [{"question": stop["detail"], "answer": text}]
            word["contract"] = True
        o = oneshot_spec.saved(repo, oneshot={"told": [*(o.get("told") or []), said],   # kept for the rewrite first:
                                              "tell_pending": [*(o.get("tell_pending") or []), word]})["oneshot"]
        if (cut := _cuts.get(repo)) is not None and word in taken(o):   # a rewrite runs: it begins again with this
            cut.set()
        if steered(spec, text, asked):   # a save that fails never leaves the turn told and the design not
            try:   # accepted and heard either way: only the mark may be missing, never a second copy on a retry
                o = oneshot_spec.saved(repo, oneshot={"told": [*o["told"][:-1], {**said, "into_turn": True}]})["oneshot"]
            except Exception as exc:
                errorlog.record("tell-heard", exc, repo=repo)
        if o.get("working") == "measure":   # the build goes back to work at once: the measurement stops
            from . import oneshot_measure   # it imports this module's neighbours
            if halt := oneshot_measure.HALTS.get(repo):
                halt.told = True   # the measurement hands the words on rather than stopping (`oneshot_measure`)
                halt.flag()   # under the shared lock: nothing here waits on a launch's resume
        # Only a parked run takes the words in now. Anywhere else a step is between its turns, and its next start
        # meets them (`diverted`); a run that parks with words waiting shows them, and `[지금 반영]` takes them in.
        if due(o) and not parked(spec):
            start(oneshot_spec.store(repo))
        elif word.get("answers") or word.get("contract") or plan_only:
            _waiting[str(spec["worktree"])] = repo
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


@router.post("/api/oneshot/spec/{repo}/tell/apply")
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


def parked(spec: dict) -> str:
    """"" when the run rests with nothing running and nothing about to: stopped with a stop the owner may resume, or
    resting at a screen that waits for the owner; otherwise why the words wait for the run's next start."""

    o = spec["oneshot"]
    if o.get("working") or o.get("inflight") or any(Path(k) == Path(spec["worktree"]) for k in list(work._busy)):
        return "구현 에이전트가 일하는 중이다 — 다음 단계가 시작될 때 반영된다"
    if (o.get("stopped") or {}).get("reason") in HARD:
        return o["stopped"]["detail"]
    return "" if o.get("stopped") or o.get("stage") in PARKED else "다음 단계가 시작될 때 반영된다"


def taken(o: dict) -> list[dict]:
    """The waiting words a rewrite takes in now. Words said while the screens are designed with the owner wait for
    the frontend build, across any backend rewrite before it; every other word is taken at once (a backend
    review's, which the screens must not be designed past, included)."""

    return [w for w in o.get("tell_pending") or [] if w["stage"] not in WAIT or o.get("stage") in FRONT]


def due(o: dict) -> bool:
    return o.get("stage") != "done" and bool(taken(o))


_claimed: dict[str, dict] = {}   # repo -> the rewrite's tree and the hold `start` took for it, from its start to its end


def start(store: oneshot.Store, held=None) -> None:
    """`retell` started under `oneshot._lock`, holding the worktree from this moment: no release, queued order or
    other turn takes it between the start and the worker (`retell` takes over the hold). `held` is a hold the
    caller hands on (`oneshot_build.send`). A rewrite already running is left as it is. A tree another turn holds,
    or a start that fails (the server going down, a save that cannot be written), gives the hold back and stops the
    run with its reason, so no `working` is left without a worker and no hold without its turn; `[지금 반영]` or
    `[재개]` tries again."""

    repo = store.key.removeprefix("spec:")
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
        spec = oneshot_spec.spec_of(store.key.removeprefix("spec:"))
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
                if not answered(oneshot_spec.store(_waiting[key])):
                    del _waiting[key]
            return any(c["tree"] and Path(c["tree"]) == Path(path) for c in _claimed.values())
    except Exception as exc:   # the worktree's own queue still goes on
        errorlog.record("tell-freed", exc, path=str(path))
        return False


def handoff(store: oneshot.Store) -> bool:
    """A stage that held the worktree passes the run to the rewrite once it let the tree go, or, with only defects
    waiting, to their repair: true when either took it, so the instruction queued for the worktree waits for that
    turn (`oneshot_review.holding`)."""

    with oneshot._lock:
        if due(o := store.get()) or not o.get("defects_pending"):
            start(store)
            return store.get().get("working") == "retell"
        then = mend(store.key.removeprefix("spec:"))
    then()
    return True


def reported(repo: str, text: str) -> dict:
    """A defect the owner saw in the program, which changes no design: never through the design model. Said into
    the build turn that runs; a measurement running stops and hands it on; a run resting at the measurement starts
    its repair now; anywhere else it waits for the next build turn. Every build turn after carries it (`told`)."""

    def change(spec: dict):
        o = spec["oneshot"]
        said = {"text": text, "ts": time.time(), "stage": o["stage"], "into_turn": False, "defect": True}
        o = oneshot_spec.saved(repo, oneshot={"told": [*(o.get("told") or []), said],
                                              "defects_pending": [*(o.get("defects_pending") or []), said]})["oneshot"]
        if o.get("working") in BUILDS and steered(spec, text, defect=True):   # a build turn fixes it now
            try:
                oneshot_spec.saved(repo, oneshot={"told": [*o["told"][:-1], {**said, "into_turn": True}],
                                                  "defects_pending": o["defects_pending"][:-1]})
            except Exception as exc:   # heard either way: the next build turn only carries it once more
                errorlog.record("tell-heard", exc, repo=repo)
        elif o.get("working") == "measure":   # the measurement stops and hands the run to the repair (`handoff`)
            from . import oneshot_measure   # it imports this module's neighbours
            if halt := oneshot_measure.HALTS.get(repo):
                halt.told = True
                halt.flag()
        else:
            return repaired(repo, spec)
    return defects(repo, change)


@router.post("/api/oneshot/spec/{repo}/tell/defects")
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


def defects(repo: str, change) -> dict:
    """`change(spec)` run under `oneshot._lock` on a run the owner may speak to; the repair turn it may return
    starts once the lock is let go, taking the tree itself."""

    oneshot_build.unstuck(repo)   # a turn gone without clearing its marks never parks the defect
    with oneshot._lock:
        spec = oneshot_spec.spec_of(repo)
        oneshot_spec.supported(spec["oneshot"])
        if spec["oneshot"].get("stage") not in OPEN:
            raise HTTPException(409, "설계를 승인한 뒤부터 주인 화면 회차(R3)까지 구현 에이전트에게 말할 수 있다")
        if (spec["oneshot"].get("stopped") or {}).get("reason") in ("result_kept", "design_input"):
            raise HTTPException(409, "이 결과에서는 구현 결함 보고를 시작할 수 없습니다.")
        then = change(spec)
    if then:
        then()
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


def repaired(repo: str, spec: dict):
    """A run resting at the measurement repairs the defects at once (`mend`); anywhere else the next build turn
    carries them."""

    return mend(repo) if spec["oneshot"].get("stage") == "measure" and not parked(spec) else None


def mend(repo: str):
    """Under `oneshot._lock`: the build turn that repairs the defects the owner reported, at the measurement, as a
    failed measurement's repair is (`oneshot_measure.repair`); the next measurement follows its build check."""

    from . import oneshot_measure   # it imports this module's neighbours
    spec = oneshot_spec.saved(repo, oneshot={"fix": "measure", "attempts": 0, "working": "build", "stopped": None})
    text = oneshot_measure.fixing(spec) or oneshot_measure.cut_text(spec) + oneshot_build.build_text(spec)
    return lambda: oneshot_build.send(repo, "build", text)


def spoken(word: dict) -> str | dict:
    """A waiting word as an agent reads it: a work-log answer with the questions it answers (`Asked`)."""

    return {"said": word["text"], "answering": word["asked"]} if word.get("asked") else word["text"]


def steered(spec: dict, text: str, asked: list | None = None, defect: bool = False) -> bool:
    """`text` said into the build agent's running oneshot turn, as a person's steer is; false when none runs."""

    try:
        run = work.attached(spec["worktree"])
    except HTTPException:
        return False
    if not isinstance(run, oneshot_build.Turn) or run.repo != spec["repo"]:
        return False
    with run.wake:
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
    with oneshot._lock:   # the check and the start as one step
        o = store.get()
        if o.get("working") == "retell":   # a rewrite took the run: it sends the next step itself
            return True
        if not due(o):
            return False
        start(store)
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


def retell(repo: str) -> None:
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
            sent = rewritten(repo)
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


REMOVED = "oneshot-removed"
COMPACT_PROMPT_BYTES = 80_000   # switch to indexed + referenced-item prompt well below CLI input truncation
COMPACT_ITEMS_BYTES = 36_000    # exact JSON budget for items explicitly referenced in the owner's words
COMPACT_INDEX_BYTES = 24_000    # compact 1-line inventory of every requirement, design item, and glossary term


def _clip_line(text: str, limit: int = 50) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else clean[:limit] + "…"


def _compact_index(spec: dict) -> str:
    o, reqs = spec["oneshot"], spec.get("requirements") or []
    lines = [f"- {r['id']}: {_clip_line(r.get('text'))}" for r in reqs]
    for sec, items in (o.get("design") or {}).items():
        for item in items or []:
            label = item.get("test_name") or item.get("name") or item.get("path") or item.get("what") or ""
            bound = item.get("after_measure")
            suffix = f" [after_measure={bound.get('episode')}]" if isinstance(bound, dict) else ""
            lines.append(f"- [{sec}] {item['id']}: {_clip_line(label)}{suffix}")
    if terms := [g["term"] for g in o.get("glossary") or [] if isinstance(g, dict) and g.get("term")]:
        lines.append("Glossary terms: " + ", ".join(terms))
    out, used = [], 0
    for line in lines:
        size = len(line.encode("utf-8")) + 1
        if used + size > COMPACT_INDEX_BYTES:
            out.append("... (more items in the committed design files)")
            break
        out.append(line)
        used += size
    return "\n".join(out)


def _referenced_items(spec: dict, said_json: str, kind) -> tuple[dict[str, list[dict]], list[str]]:
    o, reqs = spec["oneshot"], spec.get("requirements") or []
    by_id: dict[str, tuple[str, dict]] = {r["id"]: ("oneshot-spec", r) for r in reqs}
    for sec, (block, _, _) in sheet.table(kind).items():
        for item in o["design"].get(sec) or []:
            by_id[item["id"]] = (block, item)
    mentioned = [i for i in dict.fromkeys(re.findall(r"\b[A-Z]+\d+\b", said_json)) if i in by_id]
    # Items absent from docs/design/core.json (requirements, tests, assumptions) get inline JSON priority.
    in_core_json = {"oneshot-modules", "oneshot-outside", "oneshot-api"}
    ordered = sorted(mentioned, key=lambda i: (by_id[i][0] in in_core_json, mentioned.index(i)))
    included: dict[str, list[dict]] = {}
    omitted: list[str] = []
    used = 0
    for item_id in ordered:
        block, item = by_id[item_id]
        size = len(json.dumps(item, ensure_ascii=False).encode("utf-8")) + 8
        if used + size <= COMPACT_ITEMS_BYTES:
            included.setdefault(block, []).append(item)
            used += size
        else:
            omitted.append(item_id)
    return included, omitted


def rewrite_prompt(spec: dict, said: list, kind, *, review: bool, answered_review: bool) -> str:
    """Build the rewrite prompt. Small/medium designs keep the full inline format; large designs put the owner's
    words, rules, and convergence context first and point to the committed design files so CLI truncation never
    erases the instructions."""

    o = spec["oneshot"]
    said_json = json.dumps(said, ensure_ascii=False)
    instructions = (
        "\n\nWhile the product was being built, the owner said this, in their own words. An entry with `answering` "
        "answers the build agent's questions: each with its chapter, its options as the owner saw them, and the "
        f"answer chosen.\n\n{said_json}\n\nHow wiki-agent measures the product, its "
        "ear that listens to the product's sound included, is wiki-agent's own and never part of the "
        "product: words about it change no requirement, module or test here; the build turn takes them "
        "into its measurement plan.\n\nChange the design where these words change it: a requirement, "
        "a component, a choice such as the model a part runs, and every item built on what changed. Here, "
        "unlike the instructions above about returning blocks whole, return only what changes: in each "
        "design block, only the items that change or are new, each whole with its id; leave out a block "
        "where nothing changes. Omitted test timing stays approved. Set after_measure to null to "
        "explicitly return a bound case to the workspace. List the ids of items to "
        f"delete in an `{REMOVED}` block (a JSON list of ids; leave it out when none; when nothing in the "
        "design changes, that block alone, empty). When a requirement changes or is added, an "
        "`oneshot-spec` block with `requirements` holding only those requirements, whole, and `glossary` "
        "whole only when it changes.\n" + oneshot_convergence.context(spec))
    if review:
        instructions += ("\nIf progress needs new input or a new authorization, return a single oneshot-input "
                         "JSON block with a nonempty Korean string naming exactly what the owner can supply and why.")
    if answered_review:
        instructions += ("\nIf the owner's supplied input resolves the question under the current design, return "
                         "a single oneshot-plan JSON string stating which input to verify and the next authorized "
                         "implementation step. Preserve spent rights and require the normal verification.")
    classic = oneshot_spec.design_text(spec) + f"\nThe current design:\n\n{json.dumps(o['design'], ensure_ascii=False)}" + instructions
    if len(classic.encode("utf-8")) <= COMPACT_PROMPT_BYTES:
        return classic
    files = list(oneshot_spec.design_files(o))
    if spec.get("worktree"):
        present = [f for f in files if (Path(spec["worktree"]) / f).is_file()]
        files = present or files
    included, omitted = _referenced_items(spec, said_json, kind)
    parts = [
        f"The owner's sentence:\n\n{o['sentence']}\n\nThe confirmed restatement:\n\n"
        f"{json.dumps(o['intent'], ensure_ascii=False)}\n\nThe environment profile and the stack:\n\n"
        f"{oneshot_spec.environment(o)}" + instructions,
        "\nThe full current design is too large to inline here without input truncation. "
        f"Committed design files in the worktree hold the full specification and contracts: {', '.join(files)}. "
        "Use your repository read/grep tools to inspect any item not inlined below before changing it. "
        "Every item you omit from your answer remains unchanged.",
    ]
    if included:
        parts.append("\nExact current JSON of referenced items:\n\n" + json.dumps(included, ensure_ascii=False))
    if omitted:
        parts.append("\nReferenced items omitted from inline JSON due to size (read from the committed design files): "
                     + ", ".join(omitted))
    parts.append("\nCurrent requirement and design index:\n\n" + _compact_index(spec))
    return "\n".join(parts)


def by_change(spec: dict, found: dict, kind) -> dict:
    """A rewrite's answer, which carries only what changes, as the full blocks a design turn checks. Each item it
    gives replaces the stored item with its id or is added after the rest; each id in `oneshot-removed` goes;
    every other item stays exactly as stored. Requirements likewise, in `oneshot-spec` (its glossary, when given,
    whole). A design too large to write out whole in one answer still takes the owner's words (2026-12-03)."""

    o, reqs = spec["oneshot"], spec.get("requirements") or []
    named = {block for block, _, _ in sheet.table(kind).values()} | {"oneshot-spec", REMOVED}
    if not named & set(found):   # an answer that wrote nothing is no answer, never "nothing changes"
        raise ValueError(f"설계 블록이 하나도 없다 — 바뀌는 게 없으면 빈 `{REMOVED}` 블록([])만 낸다")
    gone = found.get(REMOVED, [])
    if not isinstance(gone, list) or not all(isinstance(i, str) for i in gone):
        raise ValueError(f"`{REMOVED}` 는 지울 id 의 목록이다")
    if unknown := [i for i in gone if i not in sheet.every(o["design"], reqs)]:
        raise ValueError(f"`{REMOVED}` 에 지금 설계에 없는 id 가 있다: {', '.join(unknown)}")

    def merged(old: list[dict], given, block: str) -> list[dict]:
        if not isinstance(given, list) or not all(isinstance(i, dict) and isinstance(i.get("id"), str) for i in given):
            raise ValueError(f"`{block}` 는 바뀌거나 새로 생긴 항목의 목록이다")
        new = {i["id"]: i for i in given}
        if len(new) != len(given):
            raise ValueError(f"`{block}`: 같은 id 를 두 번 냈다")
        if both := sorted(set(new) & set(gone)):
            raise ValueError(f"`{block}`: 바꾸면서 지웠다 — {', '.join(both)}")
        for item in old:
            if "after_measure" in item and item["id"] in new:
                replacement = dict(new[item["id"]])
                replacement.setdefault("after_measure", item["after_measure"])
                if replacement["after_measure"] is None:
                    del replacement["after_measure"]
                new[item["id"]] = replacement
        return [new.pop(i["id"], i) for i in old if i["id"] not in gone] + list(new.values())

    out = {block: merged(o["design"].get(name) or [], found.get(block, []), block)
           for name, (block, _, _) in sheet.table(kind).items()}
    if "oneshot-spec" in found or any(r["id"] in gone for r in reqs):
        value = found.get("oneshot-spec", {})   # a block given is checked as given: `null` or `{}` is no answer
        if not isinstance(value, dict) or "oneshot-spec" in found and not {"requirements", "glossary"} & set(value):
            raise ValueError("`oneshot-spec` 는 `requirements` 나 `glossary` 를 가진 객체다")
        out["oneshot-spec"] = {"requirements": merged(reqs, value.get("requirements", []), "oneshot-spec"),
                               "glossary": value["glossary"] if "glossary" in value else o.get("glossary") or []}
    return out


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
                with oneshot._lock:
                    if store.get().get("working") == "retell":
                        store.put(working=None)
                return None
            words, said = [w["text"] for w in pending], [spoken(w) for w in pending]
            if all(w.get("fixtures_only") or w.get("binding") or w.get("plan_only") for w in pending):
                found = (o["design"], reqs, o.get("glossary") or [], [])
                break
            review = any(w.get("review_key") for w in pending)
            answered_review = all(w.get("review_key") and w.get("asked") for w in pending)
            text = rewrite_prompt(spec, said, kind, review=review, answered_review=answered_review)
            names = sheet.blocks(kind) + ",oneshot-spec," + REMOVED
            if review:
                names += ",oneshot-input"
            if answered_review:
                names += ",oneshot-plan"
            every = set(sheet.every(o["design"], reqs))

            def check(final, attempt):
                if review:
                    blocks = oneshot_spec.blocks(final)
                    for name in ("oneshot-input", "oneshot-plan"):
                        if name in blocks:
                            value = blocks[name]
                            if (len(blocks) != 1 or not isinstance(value, str) or not 0 < len(value.strip()) <= MAX_TELL
                                    or name == "oneshot-plan" and not answered_review):
                                raise ValueError(f"{name}에는 현재 질문에 해당하는 설명 하나를 적어 주세요.")
                            return {name: value.strip()}
                return oneshot_spec.design_turn(final, attempt, spec, every,
                                                merge=lambda changes: by_change(spec, changes, kind))

            found = oneshot.turned(authored(store), "design", oneshot_spec.design_prompt(kind), text,
                                   names, check, Path(spec["worktree"]), halt=cut)
        finally:
            if _cuts.get(repo) is cut:
                del _cuts[repo]
        if found is not oneshot.CUT:
            break
    if found is None:   # stopped with its reason; the words still wait, so `[재개]` takes them in again
        return None
    disposition = found if isinstance(found, dict) else {}
    made, new_reqs, glossary, _ = (o["design"], reqs, o.get("glossary") or [], []) if disposition else found
    for w in pending:
        if approved := w.get("binding"):
            from .oneshot_contract import proposed_binding
            try:
                test, bound = proposed_binding(spec, {"test": approved["test"], "episode": approved["episode"]})
                if approved != {"test": test, **bound} or not any(t["id"] == test for t in made["tests"]):
                    raise ValueError("승인된 실측 검사와 현재 고정 검사가 달라졌습니다")
            except ValueError as exc:
                store.stop("block", str(exc))
                return None
            made = {**made, "tests": [{**t, "after_measure": bound} if t["id"] == test else t for t in made["tests"]]}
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
                      "detail": disposition.get("oneshot-input") or "기존 근거로 적용할 설계 변경을 찾지 못했습니다. 새 입력이나 변경할 조건을 알려 주세요."},
                      tell_pending=[w for w in current["tell_pending"] if w not in pending],
                      retold=[*(current.get("retold") or []), entry])
        return None
    again, changes = {"attempts": 0, "fix": None, "measure_fails": 0, "working": None}, {}
    if moved:   # committed before the run's record holds it: a failed commit leaves the record as the files are
        again["evidence_return"] = None   # a new design needs the usual split and owner approvals
        candidate = {**spec, "requirements": new_reqs, "oneshot": {**o, "design": made, "glossary": glossary}}
        if not (head := oneshot_spec.design_committed(repo, "Record the design the owner changed during the build",
                                                      candidate)):
            return None   # stopped with `folder`; the words still wait
        again |= {"design": made, "glossary": glossary, "design_head": head}
        changes["requirements"] = new_reqs
    # Past the backend, the frontend build takes the words; the backend's is not walked again, nor is it left for a
    # frontend whose tests are being rewritten (`retell_to`). A changed design, or contract tests not committed yet,
    # has the tests turn first, which hands on to that build.
    back = o.get("retell_to") or ("build-front" if o["stage"] in FRONT else "build")
    # A contract word changes pinned tests whether or not the design moved: the build never meets them unchanged.
    contract = any(w.get("contract") for w in pending)
    stage = back if o.get("tests_head") and not moved and not contract and o["stage"] != "tests" else "tests"
    if (plan and o["stage"] != "tests" or all(w.get("plan_only") for w in pending)) and o.get("tests_head"):
        stage = back
    if stage == "tests" and back == "build-front" and oneshot_build.deferred({"design": made}):
        back = "build"   # repinned evidence assertions need a new backend measurement before returning to the UI
    # One save: the design, its requirements and head, the queue and the stage stand or fall together. Only the words
    # taken in leave the queue; one said during the turn, or kept for the frontend build, waits. A result that
    # waited for the owner's verdict no longer stands for what is built next.
    from . import oneshot_measure   # it imports this module's neighbours
    with oneshot._lock:
        now = oneshot_spec.spec_of(repo)
        spec = oneshot_measure.retire(now, "주인의 변경을 반영한다 — 다시 빌드한 뒤 다시 잰다", changes, **again,
            tell_pending=[w for w in now["oneshot"].get("tell_pending") or [] if w not in pending], stage=stage,
            retell_to=back if stage == "tests" else None,
            fixture_from=oneshot_build.head(Path(spec["worktree"])) if stage == "tests" and o.get("tests_head")
            and all(w.get("fixtures_only") for w in pending) else None,
            retold=[*(o.get("retold") or []), entry])
    return stage, oneshot_build.tests_text(spec) if stage == "tests" else next_build(spec)


oneshot.DIVERTS.append(diverted)
oneshot_spec.WORKERS["retell"] = retell
work.RELEASED.append(freed)
