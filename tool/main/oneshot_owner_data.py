"""A build session on a shared machine (plan 15a): the owner's real data folders watched over its turns, its GPU
jobs ended at its boundary, and the prompt section that explains both.

`begin` writes the run's hold, `owner_watch: {turn, started}`, and starts watching before the turn is sent, as
`oneshot_needs.owe` writes its hold. `read` judges the window so far, right before a check saves anything;
`joined` ends it and settles the hold, on every exit of the check, or `settle` at `work.run_turn`'s finalization
for a turn that never reached it. A hold with no live watch was left by a server that stopped mid-turn: an
unwatched window is never taken for a clean one, so the run stops for the owner, whose resume clears it.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import owner_data
import disk_guard
from common import errorlog, masked, overlaps

from . import oneshot_runtime, oneshot_slice, oneshot_spec, specs
from .query import ROOT

LEFTOVER = "주인 데이터 폴더를 감시하지 못한 구간이 있다 — 확인 후 재개"
RESOURCES = (ROOT / "tool/prompts/oneshot-resources.md").read_text(encoding="utf-8")
_watches: dict[str, tuple] = {}   # repo -> (turn token, owner watch, worktree, session, masks, disk watch, run)
_lock = threading.Lock()


def leftover(repo: str, o: dict) -> bool:
    """A hold this server has no watch for: a window nobody watched."""

    with _lock:
        return bool(o.get("owner_watch")) and repo not in _watches


def said(entry: tuple, result: dict, disk: dict | None = None) -> str:
    """A watch's verdict masked with its session's mask (`chat.hide`, set as the turn is sent): its paths can spell
    a credential the turn held, and the text is saved and sent on."""

    from . import oneshot_needs   # it imports this module's neighbours

    every = {}   # the session's and each launch's inside the window, matched together, the longest value first
    for hide in (*entry[4], getattr(entry[3], "hide", None)):
        every |= hide or {}
    # Each mask chose its labels against its own values only: one that meets any value is chosen again against all.
    values = list(every)
    why = "; ".join(filter(None, [owner_data.reason(result) if result else "", disk_guard.reason(disk or {})]))
    return masked(why, {
        v: every[v] if not any(overlaps(x, [every[v]]) for x in values)
        else oneshot_needs.label(str(every[v]).strip("[]⟦⟧‹›«»"), values, i) for i, v in enumerate(values)})


def also(repo: str, hide: dict[str, str] | None) -> None:
    """A launch inside the build's window (`serve_check`) with secrets of its own: its mask masks the verdict too."""

    with _lock:
        if hide and (entry := _watches.get(repo)):
            entry[4].append(hide)


def begin(repo: str, tree: Path, store, token: str, text: str, note: str | None, chat=None, run=None) -> str:
    """The hold, then the watch, whose first reads are issued before this returns; `text` as sent, told first what
    the last build turn's watch saw (`note`, and an earlier turn's watch still open, closed now)."""

    found = owner_data.roots(tree)
    store.put(owner_watch={"turn": token, "started": time.time()})
    watch = owner_data.Watch(found, tree)
    disk = oneshot_runtime.disk_watch(repo, tree, [store.folder / "measure-app" / "agent"])
    entry = (token, watch, tree, chat, [], disk, run)

    def tripped(kind, why):
        if kind == "disk_floor":
            try:
                stop_floor(store, run, said(entry, {}, {"tripped": (kind, why)}))
            finally:
                if chat is not None:
                    try:
                        if run is not None and hasattr(chat, "stop"):
                            chat.stop(run.halt)
                    finally:
                        chat.close()

    disk.on_trip = tripped
    with _lock:
        old = _watches.pop(repo, None)
    stale = ""
    try:
        if old:
            try:
                result = old[1].close()
            finally:
                previous_disk = old[5].close()
            stale = said(old, result, previous_disk)
        disk.start()
    except BaseException:
        try:
            watch.close()
        finally:
            disk.close()
        raise
    with _lock:
        _watches[repo] = entry
    note = None if note and note in text else note   # a measurement's repair already quotes it
    if seen := "; ".join(filter(None, [note, stale])):   # `send` read the refusal `text` is bound to already
        return f"The server's watch of the owner's data folders, from the last build turn: {seen}\n\n{text}"
    return text


def read(repo: str) -> str:
    """The window so far, every change already delivered read and the roots taken as they are now: "" when
    clean, else the refusal's text."""

    with _lock:
        entry = _watches.get(repo)
    if entry:
        entry[5].poll()
        return said(entry, entry[1].settled(), entry[5].audit())
    return ""


def close(repo: str, store, token: str | None = None, run=None) -> str:
    """End the watch (only `token`'s, when given) and settle the hold: "" when clean, else the refusal's text."""

    with _lock:
        entry = _watches.get(repo)
        if entry is None or token is not None and entry[0] != token:
            return ""
        _watches.pop(repo)
    try:
        result = entry[1].close()
    finally:
        disk = entry[5].close()
    why = said(entry, result, disk)
    if disk.get("tripped") and disk["tripped"][0] == "disk_floor":
        stop_floor(store, run or entry[6], why)
    store.put(owner_watch=None)
    return why


def joined(repo: str, run, why=""):
    """The check's outcome with the closed watch's: a refusal says what the watch saw too, a pass is told it in
    the turn's log. Every check read it right before it saved, so a pass that stands is only told what came after."""

    if not (seen := close(repo, oneshot_spec.store(repo), getattr(run, "token", None), run)):
        return why
    if not why:
        specs.note(run, seen)
        return why
    return why if seen in why else type(why)(f"{why}\n\n{seen}")


def escalated(repo, path: Path, run, spec: dict, final: str):
    """A build turn's `escalation` (`specs._check`): its GPU jobs end and its watch is read before the author
    sees anything. A turn that wrote the owner's data is refused as its check refuses it, never handed up; a
    clean one goes up, and its watch closes on every way out, a later change told in the turn's log."""

    from . import handoff, oneshot_build, oneshot_pins   # they import this module

    if not building(run, spec):   # a person's turn, or one at an owner gate: its session and marks are its own
        return handoff.escalated(repo, path, run, spec, final)
    gpu_boundary(run.chat)
    if read(spec["repo"]):
        return oneshot_build.checked(path, run, spec, final)
    try:
        if oneshot_pins.hold(path, run, spec):
            return None
        return handoff.escalated(repo, path, run, spec, final)
    finally:
        joined(spec["repo"], run)


def building(run, spec: dict) -> bool:
    """A build turn its stage's check owns: not a person's, nor one at an owner gate."""

    from . import oneshot_build

    return oneshot_build.owns(spec) and not getattr(run, "person", False) \
        and oneshot_build.turn_stage(spec["oneshot"]) in oneshot_build.STAGES


def after_author(path: Path, run, spec: dict, final: str) -> list:
    """Once the author has answered or failed (`handoff.escalated`), before any outcome is saved: a build turn
    whose watch saw a change since is refused as its check refuses it and the answer goes unused, `[outcome]`;
    `[]` when the watch is clean or this is no build turn."""

    from . import oneshot_build

    if not building(run, spec) or not read(spec["repo"]):
        return []
    return [oneshot_build.checked(path, run, spec, final)]


def settle(run, path: Path) -> None:
    """At a turn's finalization (`work.run_turn`): a oneshot build turn's watch its check never closed is closed,
    and what it saw goes into the next build turn's note (`owner_note`). Any other turn has none."""

    if not ((token := getattr(run, "token", None)) and (repo := getattr(run, "repo", None))):
        return
    try:
        gpu_boundary(getattr(run, "chat", None))   # a turn that left before its check: its GPU jobs end with it too
    except Exception as exc:  # noqa: BLE001 -- the watch below is settled whatever this did
        errorlog.record("gpu-boundary", exc, turn=getattr(run, "turn", None), path=str(path))
    try:
        spec = specs.owner(path) or {}
        lane = (oneshot_slice.by_tree(spec, path) or {}).get("id", "") if spec.get("oneshot") else ""
        with oneshot_slice.at(lane):   # the slice's own record, which holds the watch this turn started
            store = oneshot_spec.store(repo)
            if why := close(repo, store, token, run):
                store.put(owner_note=why)
    except Exception as exc:  # noqa: BLE001 -- the turn's end goes on; the hold left stops the next send
        errorlog.record("owner-watch", exc, turn=getattr(run, "turn", None), path=str(path))


def cleared(repo: str) -> None:
    """The owner's resume: the hold and any watch go, the window is the owner's call."""

    with _lock:
        entry = _watches.pop(repo, None)
    if entry:
        entry[5].on_trip = None   # an owner's resume discards this old window without stopping the new one
        try:
            entry[1].close()
        finally:
            entry[5].close()


def measured(tree: Path) -> owner_data.Watch:
    """A server measurement's own watch over the same roots; `owner_data.reason` of its `close()` fails the
    measurement."""

    return owner_data.Watch(owner_data.roots(tree), tree)


def stop_floor(store, run, why: str) -> None:
    if run is not None:
        run.disk_floor = why
        run.halt.flag() if hasattr(run.halt, "flag") else run.halt.set()
    store.stop("disk", why)


def floor_stopped(repo: str, run) -> bool:
    """A host disk stop wins over build refusals and follow-up scheduling, without charging an attempt."""

    if why := getattr(run, "disk_floor", None):
        oneshot_spec.store(repo).stop("disk", why)
        return True
    return False


def unsent(repo: str, store, path: Path, turn, release, error=None) -> None:
    """Unwind a send that never started, preserving the disk stop even if admission itself raised."""

    from . import oneshot_build, runtime

    watch_error = ""
    try:
        if turn is not None:
            turn.unsent()
            watch_error = close(repo, store, turn.token, turn)
    finally:
        release()
    if error is not None and not floor_stopped(repo, turn):
        cut = getattr(turn, "server_cut", False)
        reason = "restart" if cut or runtime.stopping.is_set() else "block"
        detail = f"작업 턴을 보내지 못했다 — {getattr(error, 'detail', error)}"
        checkpoint = None
        if cut and not watch_error:
            checkpoint = oneshot_build.restart_point(store.get(), {"stopped": {"reason": reason}}, turn)
        store.stop(detail=watch_error or detail, **(checkpoint or {"reason": reason}))
    oneshot_build.idle(path)


def unless_stopped(run, repo: str, then):
    """Send the follow-up only while the turn still permits it, with host disk stops preserved."""

    from . import runtime

    if floor_stopped(repo, run):
        return None

    def next_turn():
        if floor_stopped(repo, run) or getattr(run, "rescue_paused", False):
            return
        if run.halt.is_set() or runtime.stopping.is_set():
            oneshot_spec.store(repo).stop("restart" if runtime.stopping.is_set() else "block",
                                          "다음 턴을 보내기 전에 멈췄다 — [재개] 로 이어 간다")
            return
        then()

    return next_turn


def gpu_boundary(chat) -> None:
    """A build turn's GPU jobs end with it: when its CLI queued one (`gpu_job.mark`), the cached CLI is closed,
    which ends its job and every runner in it, started or starting, and the mark goes. Each runner's holder note
    stays for the next holder to wait on. The next turn starts the CLI again with `--resume`."""

    import gpu_queue

    if os.name == "nt" and (job := getattr(chat, "job_uuid", "")) and (mark := gpu_queue.wrapped(job)).exists():
        chat.close()
        mark.unlink(missing_ok=True)


def resources_text(spec: dict) -> str:
    """The shared machine's section of every build-session prompt (plan 15a, "What the build is told")."""

    import machine

    found = owner_data.roots(Path(spec["worktree"])) if spec.get("worktree") else []
    agent = oneshot_spec.store(spec["repo"]).folder / "measure-app" / "agent" if spec.get("repo") else "measure-app\\agent"
    return "\n" + RESOURCES.replace("{machine}", machine.size_line() or "The machine's size could not be read.") \
        .replace("{roots}", "\n".join(f"  - `{r}`" for r in found) or "  - (none found)").replace("{agent}", str(agent))
