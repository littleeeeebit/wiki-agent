"""oneshot step 19: the owner's deep-search request, researched and rebutted until it converges.

`docs/plans/oneshot/19-owner-asks-for-deep-search.md` is the design. The server writes a dossier of what was said,
what was tried and what the owner said back; a `research` turn with web tools answers it; a `rebut` turn sends back
what repeats a tried approach or rests only on official documentation; the loop ends on `converged` or after
`MAX_ROUNDS`. The owner reads the answer and `[설계에 넣기]` sends its design word through `oneshot_tell.tell`.
State lives in the run's `oneshot.research`; the turns' files in the run folder's `research/`.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from common import errorlog

from . import channels, loop, oneshot, oneshot_spec, oneshot_tell, runtime, specs

router = APIRouter()

MAX_ROUNDS = 4
MAX_TEXT = oneshot_tell.MAX_TELL
MAX_DOSSIER_INPUT = 120_000   # characters of raw record the dossier turn reads
RESEARCH_TOOLS = "Read,Glob,Grep,WebSearch,WebFetch"   # read-only, with the web; no shell, no edit
REBUT_TOOLS = "Read,Glob,Grep"
RUNNING = ("dossier", "research", "rebut")
DEFAULTS = {"deep_model": "", "deep_effort": "high", "rebut_model": "", "rebut_effort": ""}
_threads: dict[str, threading.Thread] = {}


def settings() -> dict:
    return loop.settings(DEFAULTS)


def astra() -> str:
    """The default researcher: Codex's Astra model when the catalogue lists one, else Codex's default."""

    models = channels.codex_models()
    return next((m["id"] for m in models if "astra" in m["id"]), loop.review_model(""))


def researcher() -> dict:
    s = settings()
    return {"model": s["deep_model"] or astra(), "effort": s["deep_effort"]}


def rebutter() -> dict:
    s = settings()
    return {"model": s["rebut_model"], "effort": s["rebut_effort"]}


oneshot.ROLES["research"] = researcher
oneshot.ROLES["rebut"] = rebutter


def store(repo: str) -> oneshot.Store:
    """The research's own record: a turn's heartbeat and journal never touch the build's `inflight`. `models` rides
    along so a rebut with no model of its own runs on the run's design model (`role_config("design")`)."""

    def get() -> dict:
        o = oneshot_spec.spec_of(repo)["oneshot"]
        return {**(o.get("research") or {}), "models": o.get("models")}

    def put(**fields) -> dict:
        with oneshot._lock:
            now = oneshot_spec.spec_of(repo)["oneshot"].get("research") or {}
            return oneshot_spec.saved(repo, oneshot={"research": {**now, **fields}})["oneshot"]["research"]

    return oneshot.Store(f"research:{repo}", get, put, "state", oneshot.folder(f"spec-{repo}") / "research",
                         lambda o: True)


def materials(repo: str) -> str:
    """The raw record the dossier is built from: the owner's words, the measurements, the build's commits."""

    spec = oneshot_spec.spec_of(repo)
    o = spec["oneshot"]
    when = lambda ts: time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))   # noqa: E731
    parts = ["## The owner's words, oldest first (D = a defect seen in the running program, W = a design word)", ""]
    for w in o.get("told") or []:
        parts += [f"### {when(w['ts'])} {'D' if w.get('defect') else 'W'} (stage {w.get('stage')})", "",
                  str(w.get("text", "")).strip(), ""]
    parts += ["## Every measurement", ""]
    for m in o.get("measures") or []:
        parts.append(f"- #{m.get('n')} {when(m.get('ts', 0))} build `{str(m.get('head', ''))[:8]}` "
                     f"{m.get('status')}: {str(m.get('error') or '')[:300]} {str(m.get('notes') or '')[:600]}")
    log = specs.sh(["git", "log", "--reverse", "--format=%h %ad %s", "--date=format:%m-%d %H:%M"],
                   Path(spec["worktree"])).stdout or ""
    parts += ["", "## Every build commit, oldest first", "", log.strip()]
    text = "\n".join(parts)
    return text if len(text) <= MAX_DOSSIER_INPUT else text[-MAX_DOSSIER_INPUT:]


def verdict(final: str, streamed: str) -> dict:
    found = oneshot.block(oneshot.whole(streamed) or final, "oneshot-verdict")
    if not isinstance(found, dict) or not isinstance(found.get("converged"), bool) \
            or not all(isinstance(i, str) for i in found.get("items") or []):
        raise ValueError("`oneshot-verdict` 블록은 {converged, items} 여야 한다")
    if not found["converged"] and not found.get("items"):
        raise ValueError("수렴하지 않았다면 되돌릴 항목이 하나는 있어야 한다")
    return {"converged": found["converged"], "items": list(found.get("items") or [])}


def word(final: str, streamed: str) -> str:
    found = oneshot.block(oneshot.whole(streamed) or final, "oneshot-word")
    text = str((found or {}).get("text", "")).strip() if isinstance(found, dict) else ""
    if not 1 <= len(text) <= MAX_TEXT:
        raise ValueError(f"`oneshot-word` 블록의 text 는 1–{MAX_TEXT}자여야 한다")
    return text


def rebut_role() -> str:
    """The rebut's own model when one is set, else the run's design model."""

    return "rebut" if rebutter()["model"] else "design"


def run(repo: str) -> None:
    """From the last finished round on: a dossier written once, then research and rebut until it converges."""

    s = store(repo)
    folder = s.folder
    folder.mkdir(parents=True, exist_ok=True)
    try:
        r = s.get()
        spec = oneshot_spec.spec_of(repo)
        where = Path(spec["worktree"])
        dossier = folder / "dossier.md"
        if not dossier.is_file():
            s.put(state="dossier")
            final, _, _ = oneshot.ask(s, "design", oneshot.prompt("dossier"), materials(repo), tools="")
            dossier.write_text(final.strip() + "\n", encoding="utf-8", newline="\n")
        rounds = [x for x in r.get("rounds") or [] if x.get("verdict")]
        while True:
            n = len(rounds) + 1
            last = rounds[-1] if rounds else None
            s.put(state="research", rounds=rounds)
            text = "\n\n".join([
                "# The owner's direction", r["direction"],
                "# The dossier: what was said, what was tried, what the owner said back", dossier.read_text(encoding="utf-8"),
                *(["# Your previous round", (folder / f"round-{last['n']}.md").read_text(encoding="utf-8"),
                   "# What the critic sent back", "\n".join(f"- {i}" for i in last["verdict"]["items"])] if last else [])])
            final, meta, _ = oneshot.ask(s, "research", oneshot.prompt("research"), text, where, tools=RESEARCH_TOOLS)
            said = word(final, meta.get("streamed", ""))
            (folder / f"round-{n}.md").write_text(final.strip() + "\n", encoding="utf-8", newline="\n")
            entry = {"n": n, "word": said, "research": meta.get("asked"), "ts": time.time()}
            s.put(state="rebut", rounds=[*rounds, entry])
            final, meta, _ = oneshot.ask(
                s, rebut_role(), oneshot.prompt("rebut"),
                "\n\n".join(["# The dossier", dossier.read_text(encoding="utf-8"), f"# Research round {n}",
                             (folder / f"round-{n}.md").read_text(encoding="utf-8")]), where, tools=REBUT_TOOLS)
            judged = verdict(final, meta.get("streamed", ""))
            (folder / f"rebut-{n}.md").write_text(final.strip() + "\n", encoding="utf-8", newline="\n")
            rounds = [*rounds, {**entry, "verdict": judged, "rebut": meta.get("asked")}]
            if judged["converged"] or n >= MAX_ROUNDS:
                s.put(state="done", rounds=rounds, converged=judged["converged"], error=None)
                return
    except Exception as exc:   # a stop by the server is resumable; anything else is shown with its reason
        if runtime.stopping.is_set():
            s.put(state="stopped", error="서버가 꺼져 멈췄다 — [재개] 로 마지막에 끝난 회차부터 잇는다")
        else:
            errorlog.record("oneshot-research", exc, repo=repo)
            s.put(state="failed", error=str(exc)[:500])


def begin(repo: str) -> None:
    with oneshot._lock:
        alive = _threads.get(repo)
        if alive is not None and alive.is_alive():
            raise HTTPException(409, "딥서칭이 이미 돌고 있다")
        thread = threading.Thread(target=run, args=(repo,), daemon=True, name=f"oneshot-research-{repo}")
        _threads[repo] = thread
        thread.start()


class Ask(BaseModel):
    text: str


@router.post("/api/oneshot/spec/{repo}/research")
def ask(repo: str, body: Ask) -> dict:
    text = body.text.strip()
    if not 1 <= len(text) <= MAX_TEXT:
        raise HTTPException(400, f"딥서칭 요청은 1–{MAX_TEXT}자로 적는다")
    o = oneshot_spec.spec_of(repo)["oneshot"]
    if o.get("stage") not in oneshot_tell.OPEN:
        raise HTTPException(409, "설계를 승인한 뒤부터 주인 화면 회차(R3)까지 딥서칭을 요청할 수 있다")
    if (o.get("research") or {}).get("state") in RUNNING and _threads.get(repo) and _threads[repo].is_alive():
        raise HTTPException(409, "딥서칭이 이미 돌고 있다")
    folder = store(repo).folder
    for old in folder.glob("*.md") if folder.is_dir() else ():   # a new request starts from a new dossier
        old.unlink()
    oneshot_spec.saved(repo, oneshot={"research": {"direction": text, "ts": time.time(), "state": "dossier",
                                                    "rounds": [], "error": None}})
    begin(repo)
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


@router.post("/api/oneshot/spec/{repo}/research/resume")
def resume(repo: str) -> dict:
    r = oneshot_spec.spec_of(repo)["oneshot"].get("research") or {}
    if r.get("state") not in ("stopped", "failed"):
        raise HTTPException(409, "멈춘 딥서칭이 없다")
    begin(repo)
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


@router.post("/api/oneshot/spec/{repo}/research/apply")
def apply(repo: str) -> dict:
    r = oneshot_spec.spec_of(repo)["oneshot"].get("research") or {}
    if r.get("state") != "done" or not r.get("rounds"):
        raise HTTPException(409, "설계에 넣을 딥서칭 답이 없다")
    oneshot_tell.tell(repo, oneshot_tell.Tell(text=r["rounds"][-1]["word"]))   # step 14: the design model rewrites
    store(repo).put(state="applied", applied=time.time())
    return oneshot_spec.view(oneshot_spec.spec_of(repo))


@router.get("/api/oneshot/spec/{repo}/research/round/{n}")
def round_text(repo: str, n: int) -> dict:
    folder = store(repo).folder
    read = lambda p: p.read_text(encoding="utf-8") if p.is_file() else ""   # noqa: E731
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
    for model in (body.deep_model.strip(), body.rebut_model.strip()):
        if model and not model.startswith("codex:") and not channels.CLAUDE_MODEL.fullmatch(model):
            raise HTTPException(400, "그런 모델 이름은 받지 않는다")
    loop.store(deep_model=body.deep_model.strip(), deep_effort=body.deep_effort,
               rebut_model=body.rebut_model.strip(), rebut_effort=body.rebut_effort)
    return settings()


def recovered(repo: str, o: dict) -> None:
    """A research a restart cut is left stopped, resumable from its last finished round."""

    if (o.get("research") or {}).get("state") in RUNNING:
        store(repo).put(state="stopped", error="서버가 다시 켜져 멈췄다 — [재개] 로 마지막에 끝난 회차부터 잇는다")


oneshot_spec.RECOVERS.append(recovered)
