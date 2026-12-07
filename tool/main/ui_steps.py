"""ui_steps — step 11 of `docs/plans/ui-improve/0-overview.md`: moving between the questions a run asks.

Before any candidate is built the person can correct the proposal at the pick and have its screens shot again,
or step one question back: from the depth to the screens' pick, or from the direction to the depth.
"""

from __future__ import annotations

from fastapi import HTTPException
from pydantic import BaseModel

from . import ui_improve
from .query import current_repo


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
