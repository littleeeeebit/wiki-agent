"""oneshot step 19: the owner's deep-search request, researched and rebutted until it converges.

`docs/plans/oneshot/19-owner-asks-for-deep-search.md` is the design. The server writes a dossier of what was said,
what was tried and what the owner said back; a `research` turn with web tools answers it; a `rebut` turn sends back
what repeats a tried approach or rests only on official documentation; the loop ends on `converged` or after
`MAX_ROUNDS`. The owner reads the answer and `[설계에 넣기]` sends its design word through `oneshot_tell.tell`.
State lives in the run's `oneshot.research`; the turns' files in the run folder's `research/`.
Server requests use a separate lane record, a local dossier and one research turn for the blocked worker.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel

from common import errorlog

from . import channels, loop, oneshot, oneshot_escalate, oneshot_spec, oneshot_stop_policy, oneshot_tell, runtime, specs
from .oneshot_spec import oneshot_slice

router = APIRouter()

MAX_ROUNDS = 4
AUTO_MAX_ROUNDS = 1
MAX_TEXT = oneshot_tell.MAX_TELL
# Characters of raw record the dossier turn reads, each part on its own budget with its newest kept: the owner's
# words never give way to a long commit history.
BUDGET = {"words": 60_000, "measures": 20_000, "commits": 40_000}
RESEARCH_TOOLS = oneshot.WEB_READ_TOOLS
REBUT_TOOLS = "Read,Glob,Grep"
RUNNING = ("dossier", "research", "rebut")
DEFAULTS = {"deep_model": "", "deep_effort": "high", "rebut_model": "", "rebut_effort": ""}


def settings() -> dict:
    return loop.settings(DEFAULTS)


def astra() -> str:
    """The default researcher: Codex's Astra model when the catalogue lists one, else Codex's default."""

    from . import onboarding
    if onboarding.selected() == ["agy"]:
        return loop.review_model("")
    models = channels.codex_models()
    return next((m["id"] for m in models if "astra" in m["id"]), loop.review_model(""))


def researcher() -> dict:
    s = settings()
    model = s["deep_model"] or astra()
    return {"model": model, "effort": "" if model.startswith("agy:") else s["deep_effort"]}


def rebutter() -> dict:
    s = settings()
    return {"model": s["rebut_model"], "effort": s["rebut_effort"]}


oneshot.ROLES["research"] = researcher
oneshot.ROLES["rebut"] = rebutter


def worker_key(repo: str, *, auto: bool = False, lane: str = "") -> str:
    """Unique worker slot so owner manual research and server auto-research never collide."""

    if not auto:
        return f"research:{repo}"
    return f"research:{repo}:auto:{lane}" if lane else f"research:{repo}:auto"


def store(repo: str, *, auto: bool = False, lane: str | None = None) -> oneshot.Store:
    """The research's own record: a turn's heartbeat and journal never touch the build's `inflight`. `models` rides
    along so a rebut with no model of its own runs on the run's design model (`role_config("design")`).
    When `auto=True`, state lives in `auto_research` (per-slice for sliced runs) and its own folder/worker."""

    field = "auto_research" if auto else "research"
    effective_lane = (lane if lane is not None else oneshot_slice.lane()) if auto else ""
    folder_name = (f"auto-research-{effective_lane}" if effective_lane else "auto-research") if auto else "research"
    key = worker_key(repo, auto=auto, lane=effective_lane)

    def get() -> dict:
        if auto:
            with oneshot_slice.at(effective_lane):
                o = oneshot_spec.spec_of(repo)["oneshot"]
        else:
            o = oneshot_spec.spec_of(repo)["oneshot"]
        return {**(o.get(field) or {}), "models": o.get("models")}

    def put(**fields) -> dict:
        with oneshot._lock:
            if auto:
                with oneshot_slice.at(effective_lane):
                    now = oneshot_spec.spec_of(repo)["oneshot"].get(field) or {}
                    return oneshot_spec.saved(repo, oneshot={field: {**now, **fields}})["oneshot"][field]
            now = oneshot_spec.spec_of(repo)["oneshot"].get(field) or {}
            return oneshot_spec.saved(repo, oneshot={field: {**now, **fields}})["oneshot"][field]

    return oneshot.Store(key, get, put, "state", oneshot.folder(f"spec-{repo}") / folder_name,
                         lambda o: True)


def newest(text: str, budget: int) -> str:
    return text if len(text) <= budget else "(older entries left out)\n" + text[-budget:]


def _lane(repo: str, research: dict | None = None, *, auto: bool = False) -> str:
    """The slice or screen lane this research belongs to: explicit context, recorded lane, or displayed slice."""

    if lane := oneshot_slice.lane():
        return lane
    if research is not None:
        r = research
    elif auto:
        raw = oneshot_spec.raw(repo)
        raw_o = raw.get("oneshot") or {}
        active = oneshot_slice.current(raw)
        r = active.get("auto_research") or raw_o.get("auto_research") or raw_o.get("research") or {}
    else:
        r = oneshot_spec.raw(repo)["oneshot"].get("research") or {}
    if lane := (r.get("auto") or {}).get("lane") or r.get("lane"):
        return str(lane)
    raw = oneshot_spec.raw(repo)
    return oneshot_spec.displayed_slice(raw) if (raw.get("oneshot") or {}).get("slices") else ""


def _worktree(repo: str, spec: dict) -> Path | None:
    """An existing checkout for git history and read-only research tools: the lane's worktree, then the active
    slice's, then the repository root (Slice 1's worktree is removed before later slices finish)."""

    candidates = [spec.get("worktree")]
    active = oneshot_slice.current(oneshot_spec.raw(repo))
    if active.get("worktree"):
        candidates.append(active["worktree"])
    for raw_path in candidates:
        if raw_path and Path(raw_path).is_dir():
            return Path(raw_path)
    root = channels.repo_for(repo)
    return root if root and root.is_dir() else None


def _when(ts) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))


def _history(spec: dict, tree: Path | None, *, scoped: bool, auto: bool = False) -> str:
    from .oneshot_measure_plan import valid_seconds

    o = spec["oneshot"]
    lines, remaining = [], BUDGET["measures"]
    for m in reversed(o.get("measures") or []):
        line = (f"- #{m.get('n')} {_when(m.get('ts', 0))} build `{str(m.get('head', ''))[:8]}` "
                f"{m.get('status')}: {str(m.get('error') or '')[:300]} {str(m.get('notes') or '')[:600]}")
        if auto and isinstance(times := m.get("timings"), dict):
            # Keep each duration with its scenario and measurement identity at the history cutoff.
            for name, seconds in times.items():
                if valid_seconds(seconds):
                    pair = f" {json.dumps(name, ensure_ascii=False)}={seconds}s"
                    if len(line) + len(pair) <= remaining:
                        line += pair
        lines.append(line)
        remaining -= len(line) + 1
        if auto and remaining < 0:
            break
    measures = "\n".join(reversed(lines))
    # A missing slice base must not widen an automatic request to the entire repository.
    base = oneshot_slice.current(spec).get("slice_base") if scoped and o.get("slices") else oneshot_slice.base(spec)
    log = ""
    if tree is not None and (base or not scoped):
        since = [f"{base}..HEAD"] if base else []
        try:
            log = specs.sh(["git", "log", "--reverse", "--format=%h %ad %s", "--date=format:%m-%d %H:%M", *since],
                           tree).stdout or ""
        except OSError:
            pass
    return "\n".join(["## Every measurement", "", newest(measures, BUDGET["measures"]), "",
                      "## Every build commit, oldest first", "", newest(log.strip(), BUDGET["commits"])])


def materials(repo: str, *, lane: str = "") -> str:
    """Manual research keeps the owner's full record. An explicit slice only gets its own history."""

    with oneshot_slice.at(lane or _lane(repo)):
        spec = oneshot_spec.spec_of(repo)
        o = spec["oneshot"]
        tree = _worktree(repo, spec) or (Path(spec["worktree"]) if spec.get("worktree") else None)
        if lane and o.get("slices"):
            return _history(spec, tree, scoped=True)
        words = "\n".join(f"### {_when(w['ts'])} {'D' if w.get('defect') else 'W'} (stage {w.get('stage')})\n\n"
                          f"{str(w.get('text', '')).strip()}\n" for w in o.get("told") or [])
        return "\n".join([
            "## The owner's words, oldest first (D = a defect seen in the running program, W = a design word)", "",
            newest(words, BUDGET["words"]), "", _history(spec, tree, scoped=False)])


def _auto_dossier(spec: dict, tree: Path, blocker: dict) -> str:
    o = spec["oneshot"]
    active = oneshot_slice.current(spec)
    parts = ["## Server blocker", f"{blocker.get('kind', '')} during {blocker.get('stage', '')}", blocker.get("why", "")]
    if active:
        fields = ("id", "title", "modules", "tests", "requirements", "stage")
        parts.extend(["## Active slice", json.dumps({k: active.get(k) for k in fields}, ensure_ascii=False)])
    rejected = [r for r in (o.get("rrsi") or {}).get("history") or [] if r.get("verdict") == "rejected"]
    if rejected:
        fields = ("round", "stage", "head", "summary", "failed_hypotheses", "checks")
        parts.append("## Recent rejected attempts")
        parts.extend(json.dumps({k: r.get(k) for k in fields}, ensure_ascii=False) for r in rejected[-5:])
    parts.append(_history(spec, tree, scoped=True, auto=True))
    return "\n\n".join(parts)


def verdict(final: str, streamed: str) -> dict:
    found = oneshot.block(oneshot.whole(streamed) or final, "oneshot-verdict")
    found = found if isinstance(found, dict) else {}
    items = found.get("items")
    if not isinstance(found.get("converged"), bool) or not isinstance(items, list) \
            or not all(isinstance(i, str) and i.strip() for i in items):
        raise ValueError("`oneshot-verdict` 블록은 {converged: 참거짓, items: 비지 않은 문자열 목록} 이어야 한다")
    if found["converged"] == bool(items):   # converged sends nothing back; not converged sends something back
        raise ValueError("수렴했으면 items 는 비고, 수렴하지 않았으면 되돌릴 항목이 하나는 있어야 한다")
    return {"converged": found["converged"], "items": [i.strip() for i in items]}


def word(final: str, streamed: str) -> str:
    found = oneshot.block(oneshot.whole(streamed) or final, "oneshot-word")
    text = found.get("text") if isinstance(found, dict) else None
    text = text.strip() if isinstance(text, str) else ""
    if not 1 <= len(text) <= MAX_TEXT:
        raise ValueError(f"`oneshot-word` 블록의 text 는 1–{MAX_TEXT}자여야 한다")
    return text


def rebut_role() -> str:
    """The rebut's own model when one is set, else the run's design model."""

    return "rebut" if rebutter()["model"] else "design"


def _finish_auto(repo: str, auto: bool, s: oneshot.Store, lane: str) -> None:
    if auto or s.get().get("auto"):
        oneshot_escalate.resumed(repo, lane=lane)


def run(repo: str, *, auto: bool = False, lane: str = "") -> None:
    """Resume from the last answer for server requests or the last verdict for owner requests."""

    effective_lane = lane or _lane(repo, auto=auto)
    s = store(repo, auto=auto, lane=effective_lane)
    folder = s.folder
    folder.mkdir(parents=True, exist_ok=True)
    with oneshot_slice.at(effective_lane):
        try:
            r = s.get()
            blocker = r.get("auto") or {}
            is_auto = auto or bool(blocker)
            rounds = r.get("rounds") or []
            if is_auto:
                # A legacy worker may have stopped after saving the answer but before its rebuttal.
                rounds = [x for x in rounds if (x.get("word") or "").strip()]
                if len(rounds) >= AUTO_MAX_ROUNDS:
                    s.put(state="done", rounds=rounds, converged=True, error=None)
                    _finish_auto(repo, auto, s, effective_lane)
                    return
            else:
                rounds = [x for x in rounds if x.get("verdict")]
            spec = oneshot_spec.spec_of(repo)
            where = _worktree(repo, spec)
            if where is None:
                raise ValueError("딥서칭을 실행할 작업트리 폴더를 찾을 수 없다")
            dossier = folder / "dossier.md"
            if not dossier.is_file():
                s.put(state="dossier")
                if is_auto:
                    final = _auto_dossier(spec, where, blocker)
                else:
                    final, _, _ = oneshot.ask(s, "design", oneshot.prompt("dossier"), materials(repo), tools="")
                dossier.write_text(final.strip() + "\n", encoding="utf-8", newline="\n")
            while True:
                n = len(rounds) + 1
                last = rounds[-1] if rounds else None
                s.put(state="research", rounds=rounds)
                text = "\n\n".join([
                    "# Server request" if is_auto else "# The owner's direction", r["direction"],
                    "# Slice dossier" if is_auto else "# The dossier: what was said, what was tried, what the owner said back",
                    dossier.read_text(encoding="utf-8"),
                    *(["# Your previous round", (folder / f"round-{last['n']}.md").read_text(encoding="utf-8"),
                       "# What the critic sent back", "\n".join(f"- {i}" for i in last["verdict"]["items"])] if last else [])])
                system = oneshot.prompt("research") + "\n\n" + oneshot.PUBLISHED_SELECTION
                if is_auto:
                    system += ("\n\n" + oneshot.SINGLE_PASS + " A suspected race remains a hypothesis unless "
                               "the failing run's trace supports it.")
                    text += ("\n\nFocus strictly on diagnosing and fixing the active slice's exact blocker in the current "
                             "worktree. External citations are optional for a cause proven by local source or tests, "
                             "which cannot establish comparative advantage.\n\n" + blocker.get("why", ""))
                final, meta, _ = oneshot.ask(s, "research", system, text, where, tools=RESEARCH_TOOLS)
                said = word(final, meta.get("streamed", ""))
                # every message of the turn, not only its last: the findings and sources the critic and owner read
                (folder / f"round-{n}.md").write_text((meta.get("streamed") or final).strip() + "\n", encoding="utf-8",
                                                      newline="\n")
                entry = {"n": n, "word": said, "research": meta.get("asked"), "ts": time.time()}
                if is_auto and n >= AUTO_MAX_ROUNDS:
                    entry["verdict"] = {"converged": True, "items": []}
                    s.put(state="done", rounds=[*rounds, entry], converged=True, error=None)
                    _finish_auto(repo, auto, s, effective_lane)
                    return
                s.put(state="rebut", rounds=[*rounds, entry])
                final, meta, _ = oneshot.ask(
                    s, rebut_role(), oneshot.prompt("rebut"),
                    "\n\n".join(["# The dossier", dossier.read_text(encoding="utf-8"), f"# Research round {n}",
                                 (folder / f"round-{n}.md").read_text(encoding="utf-8")]), where, tools=REBUT_TOOLS)
                judged = verdict(final, meta.get("streamed", ""))
                (folder / f"rebut-{n}.md").write_text((meta.get("streamed") or final).strip() + "\n", encoding="utf-8",
                                                      newline="\n")
                rounds = [*rounds, {**entry, "verdict": judged, "rebut": meta.get("asked")}]
                if judged["converged"] or n >= MAX_ROUNDS:
                    s.put(state="done", rounds=rounds, converged=judged["converged"], error=None)
                    _finish_auto(repo, auto, s, effective_lane)   # one the server asked for sends the build on
                    return
        except Exception as exc:   # a stop by the server is resumable; anything else is shown with its reason
            if runtime.stopping.is_set():
                s.put(state="stopped", error="서버가 꺼져 멈췄다 — [재개] 로 마지막에 끝난 회차부터 잇는다")
            else:
                errorlog.record("oneshot-research", exc, repo=repo)
                s.put(state="failed", error=str(exc)[:500])
                _finish_auto(repo, auto, s, effective_lane)   # one the server asked for stops the run with why


def begin(repo: str, check=lambda r: None, *, auto: bool = False) -> None:
    """`check` and the start in one hold of the lock, after the check that no research of this slot is alive: two
    requests never both pass it. `check` reads the record and may refuse, or write what a new request starts from.
    The worker is one of `oneshot._workers`, so shutdown joins it (`oneshot.close_all`)."""

    with oneshot._lock:
        if runtime.stopping.is_set():   # shutdown has taken its worker list: nothing new starts or is replaced
            raise HTTPException(503, "서버가 종료 중이다. 다시 시작한 뒤 이어가라")
        lane = oneshot_slice.lane() if auto else _lane(repo)
        key = worker_key(repo, auto=auto, lane=lane)
        alive = oneshot._workers.get(key)
        if alive is not None and alive.is_alive():
            raise HTTPException(409, "딥서칭이 이미 돌고 있다")
        check(oneshot_spec.spec_of(repo)["oneshot"])
        target_lane = oneshot_slice.lane() if auto else _lane(repo)

        def in_lane() -> None:
            with oneshot_slice.at(target_lane):
                if auto:
                    run(repo, auto=True, lane=target_lane)
                else:
                    run(repo)

        thread = threading.Thread(target=in_lane, daemon=True, name=f"oneshot-{key}")
        oneshot._workers[key] = thread
        thread.start()


class Ask(BaseModel):
    text: str


class Resume(BaseModel):
    auto: bool = False


@router.post("/api/oneshot/spec/{repo}/research")
@oneshot_spec.on_displayed_lane
def ask(repo: str, body: Ask) -> dict:
    text = body.text.strip()
    if not 1 <= len(text) <= MAX_TEXT:
        raise HTTPException(400, f"딥서칭 요청은 1–{MAX_TEXT}자로 적는다")

    def fresh(o: dict) -> None:   # a new request starts from a new dossier
        if not oneshot_stop_policy.can_research(o.get("stopped")):
            raise HTTPException(409, oneshot_stop_policy.block_message(o.get("stopped")))
        if o.get("stage") not in oneshot_tell.OPEN:
            raise HTTPException(409, "설계를 승인한 뒤부터 주인 화면 회차(R3)까지 딥서칭을 요청할 수 있다")
        folder = store(repo).folder
        for old in folder.glob("*.md") if folder.is_dir() else ():
            old.unlink()
        oneshot_spec.saved(repo, oneshot={"research": {"direction": text, "ts": time.time(), "state": "dossier",
                                                        "lane": oneshot_slice.lane(), "rounds": [], "error": None}})

    begin(repo, fresh)
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


@router.post("/api/oneshot/spec/{repo}/research/resume")
@oneshot_spec.on_displayed_lane
def resume(repo: str, body: Resume | None = Body(default=None)) -> dict:
    is_auto = bool(body and body.auto)
    field = "auto_research" if is_auto else "research"

    def stopped(o: dict) -> None:
        r = o.get(field) or {}
        if r.get("state") not in ("stopped", "failed"):
            raise HTTPException(409, "멈춘 딥서칭이 없다")
        lane = _lane(repo, r, auto=is_auto)
        next_state = "research" if (store(repo, auto=is_auto, lane=lane).folder / "dossier.md").is_file() else "dossier"
        updates = {field: {**r, "lane": lane, "state": next_state, "error": None}}
        if r.get("auto"):
            updates.update(working="research", stopped=None)
            raw_o = oneshot_spec.raw(repo)["oneshot"]
            if lane and lane != oneshot_slice.SCREEN and not raw_o.get("screen") and raw_o.get("stopped"):
                with oneshot_slice.at(""):
                    oneshot_spec.saved(repo, oneshot={"stopped": None})
        with oneshot_slice.at(lane):
            oneshot_spec.saved(repo, oneshot=updates)

    begin(repo, stopped, auto=is_auto)
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


class Shown(BaseModel):
    ts: float   # the research the owner's screen shows (`research.ts`)


def shown(repo: str, ts: float, *, auto: bool = False) -> dict:
    field = "auto_research" if auto else "research"
    r = oneshot_spec.spec_of(repo)["oneshot"].get(field) or {}
    if r.get("ts") != ts:   # another window asked again: what this screen shows is not the research there now
        raise HTTPException(409, "화면의 딥서칭이 지금 것이 아니다 — 새로 읽고 다시 하라")
    return r


@router.post("/api/oneshot/spec/{repo}/research/apply")
@oneshot_spec.on_displayed_lane
def apply(repo: str, body: Shown) -> dict:
    with oneshot._lock:   # the answer checked is the answer sent
        r = shown(repo, body.ts)
        if r.get("state") != "done" or not r.get("rounds"):
            raise HTTPException(409, "설계에 넣을 딥서칭 답이 없다")
        oneshot_tell.tell(repo, oneshot_tell.Tell(text=r["rounds"][-1]["word"]))   # step 14: the design model rewrites
        store(repo).put(state="applied", applied=time.time())
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


@router.get("/api/oneshot/spec/{repo}/research/round/{n}")
@oneshot_spec.on_displayed_lane
def round_text(repo: str, n: int, ts: float, auto: bool = False) -> dict:
    read = lambda p: p.read_text(encoding="utf-8") if p.is_file() else ""   # noqa: E731
    with oneshot._lock:   # a new request replaces these files under the same lock: never another research's text
        r = shown(repo, ts, auto=auto)   # a run that exists, and the research its screen shows; only then its folder is resolved
        lane = _lane(repo, r, auto=auto) if auto else None
        folder = store(repo, auto=auto, lane=lane).folder
        return {"research": read(folder / f"round-{n}.md"), "rebut": read(folder / f"rebut-{n}.md"),
                "dossier": read(folder / "dossier.md")}


class Settings(BaseModel):
    deep_model: str = ""
    deep_effort: str = "high"
    rebut_model: str = ""
    rebut_effort: str = ""


@router.get("/api/oneshot/research/settings")
def get_settings() -> dict:
    return settings()


@router.post("/api/oneshot/research/settings")
def set_settings(body: Settings) -> dict:
    for model, effort in ((body.deep_model.strip(), body.deep_effort), (body.rebut_model.strip(), body.rebut_effort)):
        if channels.checked_agy(model, effort):
            continue
        if model and not model.startswith("codex:") and not channels.CLAUDE_MODEL.fullmatch(model):
            raise HTTPException(400, "그런 모델 이름은 받지 않는다")
    loop.store(deep_model=body.deep_model.strip(), deep_effort=body.deep_effort,
               rebut_model=body.rebut_model.strip(), rebut_effort=body.rebut_effort)
    return settings()


def _recover_auto_slot(repo: str, lane: str, record: dict, working, stopped) -> None:
    if record.get("state") in RUNNING:
        store(repo, auto=True, lane=lane).put(
            state="stopped", error="서버가 다시 켜져 멈췄다 — [재개] 로 마지막에 끝난 회차부터 잇는다")
        if lane:
            record = (oneshot_slice.find(oneshot_spec.raw(repo), lane) or {}).get("auto_research") or {}
        else:
            record = oneshot_spec.raw(repo)["oneshot"].get("auto_research") or {}
    if record.get("auto") and record.get("state") in ("failed", "stopped") and working == "research" and not stopped:
        with oneshot_slice.at(lane):
            oneshot_escalate.resumed(repo, lane=lane)


def recovered(repo: str, o: dict) -> None:
    """A research a restart cut is left stopped, resumable from its last finished round. Also reconciles a
    split-brain slice where an earlier failed auto-research wrote `stopped` to root and left the slice `working`."""

    r = o.get("research") or {}
    if r.get("state") in RUNNING:
        store(repo).put(state="stopped", error="서버가 다시 켜져 멈췄다 — [재개] 로 마지막에 끝난 회차부터 잇는다")
    if r.get("auto") and r.get("state") in ("failed", "stopped") and not o.get("screen"):
        active = oneshot_slice.current({"oneshot": o})
        if active.get("working") == "research" and not active.get("stopped"):
            with oneshot_slice.at(active["id"]):
                oneshot_escalate.resumed(repo)
            if o.get("stopped"):
                with oneshot_slice.at(""):
                    oneshot_spec.saved(repo, oneshot={"stopped": None})
    if not o.get("slices"):
        _recover_auto_slot(repo, "", o.get("auto_research") or {}, o.get("working"), o.get("stopped"))
    for s in oneshot_slice.lanes(o):
        _recover_auto_slot(repo, s["id"], s.get("auto_research") or {}, s.get("working"), s.get("stopped"))


oneshot_spec.RECOVERS.append(recovered)
