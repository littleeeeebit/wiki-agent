"""A repair the server's checks keep refusing never parks the run (owner, 2026-12-02).

A refused build check (`oneshot_build`) and a failed measurement (`oneshot_measure.decided`) go back to the build
with their reason. Two things are counted, not one:

- Progress. A reason not seen since the count last started is progress: the count starts again at 1, so a repair
  that keeps getting further is never stopped. Digits are ignored in the comparison (sizes, pids, times), and
  past `MAX_SEEN` distinct reasons nothing new counts as progress, so two reasons taking turns end too.
- Stuck. At the cap, the first time a reason holds the run, a deep search of its cause runs (`oneshot_research`,
  marked `auto`), and when it ends the build is sent on with its answer, the count started again. The same reason
  at the cap after that becomes evidence for design review. Once the owner starts that path, a new
  design/failure pair goes back to the designer automatically.
"""

from __future__ import annotations

import re
import time

from fastapi import HTTPException

from . import oneshot_lost, oneshot_spec
from .oneshot_spec import oneshot_slice

DIGITS = re.compile(r"\d+")
MAX_SEEN = 10


def key(why: str) -> str:
    return DIGITS.sub("#", " ".join(str(why).split()))[:300]


def counted(o: dict, field: str, why: str) -> dict:
    """`field` and its seen reasons after a refusal `why`, as fields to save: 1 on a reason new since the count
    last started (a count at 0 starts afresh), one more on one seen."""

    seen = list(o.get(f"{field}_seen") or []) if o.get(field) else []
    k = key(why)
    new = k not in seen and len(seen) < MAX_SEEN
    return {field: 1 if new else int(o.get(field) or 0) + 1, f"{field}_seen": [*seen, k] if new else seen}


def stuck(repo: str, store, kind: str, stage: str, why: str, stop: str) -> None:
    """Research a new recurring failure, then route a researched failure to design review."""

    from . import oneshot_research   # it imports this module's neighbours
    k = key(why)
    direction = ("Not the owner's words: the server asks. The server's checks refused the build's repair "
                 f"several times for the same reason:\n\n{why}\n\nFind why it keeps failing, outside the approaches "
                 "the build already tried (the dossier lists them), and say the fix the build should make.")

    lane = oneshot_slice.lane()

    def fresh(o: dict) -> None:
        folder = oneshot_research.store(repo).folder
        for old in folder.glob("*.md") if folder.is_dir() else ():
            old.unlink()
        oneshot_spec.saved(repo, oneshot={"working": "research", "escalated": [*(o.get("escalated") or []), k],
                                          "research": {"direction": direction, "ts": time.time(), "state": "dossier",
                                                       "lane": lane, "rounds": [], "error": None, "auto": {
                                                           "kind": kind, "stage": stage, "why": why, "stop": stop,
                                                           "lane": lane}}})

    try:
        with oneshot_spec.worker_handoff(store, defer_to_turn=True) as o:
            if o is None:
                return
            if k in (o.get("escalated") or []):
                from . import oneshot_stuck
                oneshot_stuck.reconsider(repo, store, stop, f"딥서칭 뒤에도 같은 이유로 막혔습니다. {why}", k)
                return
            oneshot_research.begin(repo, fresh)
    except HTTPException as exc:   # one the owner asked for is running: their answer comes first, then they decide
        store.stop(stop, f"{why} — 자동 딥서칭을 시작하지 못했다: {exc.detail}")


def resumed(repo: str) -> None:
    """When an `auto` deep search ends: the build sent on with its answer, or, if it did not finish, the owner's
    stop with why."""

    from . import oneshot_build, oneshot_measure, oneshot_owner_data   # they import this module's neighbours
    raw_o = oneshot_spec.raw(repo)["oneshot"]
    r = raw_o.get("research") or {}
    if not (auto := r.get("auto")):
        return
    lane = auto.get("lane") or r.get("lane") or oneshot_slice.lane()
    if not lane and raw_o.get("slices") and not raw_o.get("screen"):
        lane = raw_o.get("active_slice") or ""
    with oneshot_slice.at(lane):
        store = oneshot_spec.store(repo)
        if r.get("state") != "done" or not r.get("rounds"):
            store.stop(detail=f"{auto['why']} — 자동 딥서칭이 끝나지 않았다: {r.get('error') or r.get('state')}",
                       **oneshot_lost.reason(r.get("error") or "", auto["stop"]))   # its provider lost (plan 21c)
            return
        said = (f"The server's checks refused this run several times for the same reason:\n\n{auto['why']}\n\nA deep "
                f"search looked for the cause outside what was tried. Its answer:\n\n{r['rounds'][-1]['word']}\n\nUse it: "
                "find the cause, fix it, and finish the turn again.\n\n")
        with oneshot_spec.worker_handoff(store) as current:
            if current is None:
                return
            fields = {"fix": "measure", "measure_fails": 0} if auto["kind"] == "measure" else {}
            stage = "build" if auto["kind"] == "measure" else auto["stage"]
            spec = oneshot_spec.saved(repo, oneshot={**fields, "attempts": 0, "working": stage, "stopped": None})
        if auto["kind"] == "measure":
            oneshot_build.send(repo, "build", said + (oneshot_measure.fixing(spec) or oneshot_build.build_text(spec)))
            return
        oneshot_build.send(repo, auto["stage"], said + (oneshot_build.build_text(spec) if auto["stage"] == "build" else "")
                           + oneshot_owner_data.resources_text(spec))
