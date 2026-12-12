"""Candidate kept checks and localized repairs share the same owned shooting session."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from . import ui_improve


class Shots:
    """Keep preflight, kept checks and deferred detection on the same owned app server."""

    def __init__(self, w: ui_improve.Worker, browser, url: str, path: Path):
        self.w, self.browser, self.url, self.path = w, browser, url, path

    def __call__(self, route: dict, picture, reach=None, *, scan: bool = True, progress=None):
        from . import ui_improve

        return ui_improve.taken(self.w, self.browser, self.url, self.path, route, picture, reach,
                                scan=scan, progress=progress)

    def prepare(self, route: dict) -> None:
        from . import refactor, ui_improve

        if self.w.halt.is_set():
            raise refactor.Stop("cancelled")
        self.w.phase = f"prepare {route['path']}"
        ui_improve.shoot(self.browser, self.url, route, ui_improve.WIDTHS[0], None)

    def detect(self, route: dict) -> list[dict]:
        from . import refactor, ui_improve, ui_scan

        found = []
        for width in ui_improve.WIDTHS[:1] if route.get("size") else ui_improve.WIDTHS:
            if self.w.halt.is_set():
                raise refactor.Stop("cancelled")
            self.w.phase = f"detect {route['path']} {width}"
            with ui_improve.captured(self.browser, self.url, route, width, None):
                found += ui_improve.detected(self.path, ui_scan.port(self.browser),
                                             ui_improve.viewport(route, width)[0], halt=self.w.halt)
        return found


def repair_text(item: dict) -> str:
    return ("\n\nYou already made a change for this, and it is not finished:\n\n"
            + "\n".join(f"- {p}" for p in item["problems"])
            + "\n\nFix that in this worktree and keep the rest of the change. End with the same `ui-candidate` "
            "block, for the candidate as it now stands.\n")


def local_repair(run: dict, screens: list[dict], item: dict, kept: dict) -> str:
    from . import ui_candidates

    current = {k: item.get(k) for k in ("summary", "label", "answers", "folded")}
    return (f"Repair candidate {item['id']} only on {ui_candidates.where(screens)}. "
            "Make minimal, surgical edits to restore the "
            "missing controls or their openers. Do not touch or restyle passing screens.\n\n"
            + ui_candidates.held_each({s["name"]: kept[s["name"]] for s in screens}, run, screens)
            + "\n\nCurrent candidate metadata (preserve the existing summary, label, answers and untouched folds):\n"
            + json.dumps(current, ensure_ascii=False) + ui_candidates.repair_text(item) + "\n" + ui_candidates.BLOCK)


def missing(path: Path, c: dict, screens: list[dict], kept: dict, item: dict, shot: dict) -> list[str]:
    """What a built candidate lost, at any width: by the marked actions (`ui_actions.missed`), or in a run from
    before the marks, any element of the kept record."""

    from . import ui_actions, ui_improve

    many, out = len(screens) > 1, []
    for s in screens:
        name, record = s["name"], shot[s["name"]][2]
        if "marks" in c:
            stays = ui_actions.queried(path, kept[name])
            found = (p for width in ui_improve.WIDTHS for p in ui_actions.missed(
                ui_actions.of(s), c["marks"], item.get("folded") or [], kept[name][str(width)], record[str(width)],
                ui_actions.always(kept[name][str(width)], stays)))
        else:
            found = (p for width in ui_improve.WIDTHS for p in ui_improve.lost(kept[name][str(width)], record[str(width)]))
        out += [(f"`{name}` " if many else "") + p for p in found]
    return list(dict.fromkeys(out))


def checked(w: ui_improve.Worker, run: dict, item: dict, path: Path, screens: list[dict], kept: dict,
            folder: Path, focus: list[str] = ()) -> tuple[dict, dict]:
    from . import ui_actions, ui_candidates, ui_improve

    positions = {s["name"]: n for n, s in enumerate(screens)}
    wanted = set(focus or positions)
    order = [s for s in run["screens"] if s["name"] in wanted]
    last = run["screens"].index(order[-1])
    shot, failed = {}, {}
    with ui_improve.opened(w, path, run["profile"]) as take:
        # Even skipped predecessors can mutate the seeded backend through their ready scripts.
        for s in run["screens"][:last + 1]:
            name = s["name"]
            if name not in wanted:
                if s.get("ready"):
                    take.prepare(s)
                continue
            n = positions[name]
            sub = folder if n == 0 else folder / f"screen-{n + 1}"
            sub.mkdir(exist_ok=True)
            ids = {a["id"] for a in ui_actions.of(s)}
            openers = list(dict.fromkeys(f["opener"] for f in item.get("folded") or () if f["action"] in ids))
            reach = ui_actions.reacher(openers, ui_improve.KEPT, ui_improve.settled) if openers else None
            shot[name] = take(s, lambda width, sub=sub: sub / f"{width}.png", reach, scan=False)
            if problems := ui_candidates.missing(path, run["candidates"], [s], kept, item, shot):
                failed[name] = problems
        if not failed and not focus:
            for s in order:
                shots, found, record = shot[s["name"]]
                shot[s["name"]] = shots, ui_improve.merged(found + take.detect(s)), record
    return {s["name"]: shot[s["name"]] for s in screens if s["name"] in shot}, failed
