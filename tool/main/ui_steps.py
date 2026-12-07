"""ui_steps — steps 11 and 12 of `docs/plans/ui-improve/0-overview.md`: the pick, and moving between the questions
a run asks.

Every proposed screen is shot at PC and phone width and checked by `impeccable detect` at both, so the pick shows
each card with what the detector found. Before any candidate is built the person can correct the proposal at the
pick and have its screens shot again, or step one question back: from the depth to the screens' pick, or from the
direction to the depth.
"""

from __future__ import annotations

import shutil

from fastapi import HTTPException
from pydantic import BaseModel

from . import refactor, ui_improve
from .query import current_repo

SHOWN = 30   # a card's findings kept for the pick, Floor first


def previewed(w: ui_improve.Worker, run: dict) -> dict:
    """Every proposed screen as it is now, shot at each of `SEEN` (once at its host's size) with its `ready` script
    and checked by the detector there, for the person to pick from: the proposal is tried before anything is judged.
    A screen whose script or page fails keeps the reason in place of its picture; an app that does not start keeps
    it for the whole list, so the command can still be corrected at the pick."""

    folder = ui_improve.folder_of(w.repo.name, w.rid) / "previews"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    shown, fault, seen = [], "", ui_improve.SEEN
    path = ui_improve.checkout(w, run)
    try:
        with ui_improve.launched(w, path, run["proposed"]) as (browser, url):
            for n, route in enumerate(run["proposed"]["routes"], 1):
                if w.halt.is_set():
                    raise refactor.Stop("cancelled")
                w.phase = f"preview {route['name']}"
                pictures, errors, found = {}, [], []
                try:
                    for width in seen[:1] if route.get("size") else seen:
                        picture = folder / f"{n}-{width}.png"
                        _, said, wide = ui_improve.shoot(browser, url, route, width, picture)
                        pictures[str(width)], errors = str(picture), errors + [e for e in said if e not in errors]
                        found += [{"source": "page", "tier": "floor", "what": e, "widths": [width]} for e in said]
                        if wide:
                            found.append({"source": "page", "tier": "floor", "widths": [width],
                                          "what": "가로로 넘친다 (scrollWidth 가 화면 폭보다 크다)"})
                        found += ui_improve.detected(path, url + route["path"], *ui_improve.viewport(route, width),
                                                     halt=w.halt)
                    shown.append({"name": route["name"], "picture": pictures[str(seen[0])], "pictures": pictures,
                                  "errors": errors[:3], "findings": ui_improve.merged(found)[:SHOWN]})
                except refactor.Stop as exc:
                    if exc.reason != "ready":
                        raise
                    shown.append({"name": route["name"], "fault": exc.detail})
                except Exception as exc:   # the page itself: one screen's failure, not the list's
                    shown.append({"name": route["name"], "fault": str(exc).splitlines()[0][:300]})
    except refactor.Stop as exc:
        if exc.reason != "app":
            raise
        fault = exc.detail
    if w.halt.is_set():   # a stop during the last shot: the run stops rather than waiting at the pick
        raise refactor.Stop("cancelled")
    return w.note(previews={"screens": shown, "fault": fault}, phase="confirm", state="waiting")


ui_improve.PHASES.update(preview=previewed)


@ui_improve.router.post("/api/ui/runs/{rid}/preview")
def repreview(rid: str, body: ui_improve.Profile) -> dict:
    """The proposal as the person corrected it at the pick, its command or its screens, shot again before the pick."""

    repo = current_repo()
    with ui_improve._files:
        run = ui_improve.mine(repo, rid)
        if run["state"] != "waiting" or run["phase"] != "confirm":
            raise HTTPException(409, "화면을 고르는 단계에서만 다시 찍는다")
        try:
            proposed = ui_improve.profile_shape(body.model_dump(exclude={"screens", "screen"}))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        run = ui_improve.update(repo.name, rid, proposed=proposed, previews=None, phase="preview", state="stopped")
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)


class Back(BaseModel):
    to: str   # `confirm`: pick the screens again; `depth`: pick the depth again


@ui_improve.router.post("/api/ui/runs/{rid}/back")
def back(rid: str, body: Back) -> dict:
    """One question back, before any candidate is built: from the depth to the screens' pick, whose pictures stay,
    or from the direction to the depth, whose concepts go."""

    repo = current_repo()
    with ui_improve._files:
        run = ui_improve.mine(repo, rid)
        c = run.get("candidates") or {}
        allowed = {"confirm": "depth", "depth": "presets"}
        if run["state"] != "waiting" or allowed.get(body.to) != run["phase"] or c.get("items"):
            raise HTTPException(409, "지금은 그 단계로 돌아갈 수 없다")
        if body.to == "confirm":
            return ui_improve.update(repo.name, rid, phase="confirm", screens=None, candidates=None)
        return ui_improve.update(repo.name, rid, phase="depth", candidates={
            "screens": c.get("screens") or [], "depth": "", "identity": "", "items": []})
