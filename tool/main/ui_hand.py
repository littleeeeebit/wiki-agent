"""ui_hand — step 12 of `docs/plans/ui-improve/0-overview.md`: what the person adds by hand.

At the direction, before any candidate is built, the person may correct a screen's purpose line, which every
builder keeps, and add a reference site of their own to a concept, shot at PC and phone width as the concept turn's
are. Once candidates are built, two of them may be mixed into one more: its builder reads both changes and their
pictures and keeps what each does best. Taking one part of another candidate into this one is a revise round
(`ui_refine.take_of`).
"""

from __future__ import annotations

import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

from fastapi import HTTPException
from pydantic import BaseModel, Field

from . import ui_actions, ui_candidates, ui_improve
from .ui_mockups import source_text
from .query import current_repo

REFERENCES = 4   # a concept's reference pages, the person's included


def directing(repo: Path, rid: str) -> tuple[dict, dict]:
    """A run waiting at the direction, before its candidates: `(run, candidates)`; call under `_files`."""

    run = ui_improve.mine(repo, rid)
    c = run.get("candidates") or {}
    if run["state"] != "waiting" or run["phase"] != "presets" or not c.get("concepts"):
        raise HTTPException(409, "후보 방향을 확인하는 단계에서만 고친다")
    return run, c


class Marks(BaseModel):
    marks: dict[str, str]


@ui_improve.router.put("/api/ui/runs/{rid}/candidates/marks")
def save_marks(rid: str, body: Marks) -> dict:
    repo = current_repo()
    with ui_improve._files:
        run, c = directing(repo, rid)
        try:
            marks = ui_actions.marks_shape(body.marks, ui_actions.everyone(ui_candidates.screens_of(run)))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        ui_improve.update(repo.name, rid, candidates={**c, "marks": marks})
        return {"marks": marks}


class Purpose(BaseModel):
    screen: str
    purpose: str = Field(min_length=1, max_length=300)


@ui_improve.router.put("/api/ui/runs/{rid}/candidates/purpose")
def purposed(rid: str, body: Purpose) -> dict:
    """A screen's purpose line as the person wrote it; every builder keeps it."""

    repo = current_repo()
    with ui_improve._files:
        _, c = directing(repo, rid)
        purposes = c.get("purposes") or []
        if body.screen not in {p["screen"] for p in purposes} or not body.purpose.strip():
            raise HTTPException(400, "고른 화면의 목적을 한 줄로 적어라")
        # `typed`: the person's own words, which the card shows as written, never translated
        purposes = [{**p, "purpose": body.purpose.strip(), "typed": True} if p["screen"] == body.screen else p
                    for p in purposes]
        return ui_improve.update(repo.name, rid, candidates={
            **c, "purposes": purposes, "identity": ui_candidates.identity_of(purposes, c.get("hold", ""))})


class Reference(BaseModel):
    url: str = Field(pattern=r"^https?://\S+$", max_length=500)
    concept: int = Field(ge=0)   # which concept, by its place in the list


@ui_improve.router.post("/api/ui/runs/{rid}/candidates/references")
def referenced(rid: str, body: Reference) -> dict:
    """A reference site the person names, shot at PC and phone width and added to one concept; a page that cannot
    be shot at either width is refused, not added."""

    repo = current_repo()
    with ui_improve._files:
        name = room(*directing(repo, rid), body)
    # Shot outside the lock, into its own folder: an outside page may take its time, and another may be shot
    # meanwhile. The run's own stop does not reach this request.
    folder = ui_improve.folder_of(repo.name, rid) / "references" / f"added-{uuid.uuid4().hex[:12]}"
    worker = SimpleNamespace(halt=threading.Event(), phase="")
    [shot] = ui_candidates.referenced(worker, [{"references": [{"url": body.url, "take": ""}]}], folder)
    ref = {**shot["references"][0], "added": True}
    if not ref["shots"]:
        reason = ref.get("fault") or ", ".join(ref.get("issues") or [])
        raise HTTPException(422, f"참고 사이트를 찍지 못했다 — {reason}")
    with ui_improve._files:   # it may have moved on meanwhile: asked again, or added to by another request
        run, c = directing(repo, rid)
        if room(run, c, body) != name:
            raise HTTPException(409, "그사이 구성이 다시 만들어졌다 — 새 구성에 다시 더한다")
        concepts = [{**k, "references": [*(k.get("references") or []), ref]} if n == body.concept else k
                    for n, k in enumerate(c["concepts"])]
        return ui_improve.update(repo.name, rid, candidates={**c, "concepts": concepts})


def room(run: dict, c: dict, body: Reference) -> str:
    """The name of the concept a reference goes to, refused when it is not there, full, or has the page already."""

    if body.concept >= len(c["concepts"]):
        raise HTTPException(400, "있는 구성에만 더한다")
    concept = c["concepts"][body.concept]
    refs = concept.get("references") or []
    if len(refs) >= REFERENCES or body.url in {r["url"] for r in refs}:
        raise HTTPException(409, f"한 구성의 참고 사이트는 서로 다른 {REFERENCES}개까지다")
    return concept["name"]


class Mix(BaseModel):
    ids: list[int] = Field(min_length=2, max_length=2)


@ui_improve.router.post("/api/ui/runs/{rid}/candidates/mix")
def mix(rid: str, body: Mix) -> dict:
    """One more candidate, built from two: its builder reads both changes, sees both pictures and keeps what each
    does best for the purpose."""

    repo = current_repo()
    with ui_improve._files:
        run = ui_candidates.ready(repo, rid)
        c = run.get("candidates") or {}
        both = [next((i for i in c.get("items", []) if i["id"] == n and i["state"] == "done"), None) for n in body.ids]
        if body.ids[0] == body.ids[1] or None in both:
            raise HTTPException(400, "다 만들어진 서로 다른 후보 둘을 섞는다")
        # The brief stays with the candidate, its revisions read it; the two changes go to its first build only.
        brief = (f"Mix candidates {both[0]['id']} and {both[1]['id']} into one: keep what each does best for the "
                 "purpose and leave out what fights the other — one composition, not the two side by side. "
                 + " ".join(f"Candidate {i['id']} ({ui_candidates.took(i)}): {i.get('summary', '')}" for i in both))
        diffs = "".join(f"\n\nCandidate {i['id']}'s design/source:\n\n````\n"
                        f"{source_text(repo, run, i)}\n````" for i in both)
        item = {"id": len(c["items"]) + 1, "preset": "mix", "mix": body.ids, "brief": brief, "diffs": diffs,
                "state": "queued", "repairs": 0}
        run = ui_improve.update(repo.name, rid, state="stopped", phase="build", stopped=None,   # back to comparing
                                candidates={**c, "focus": None, "items": [*c["items"], item]})
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)
