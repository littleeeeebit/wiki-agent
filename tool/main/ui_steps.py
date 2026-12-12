"""ui_steps — steps 11 and 12 of `docs/plans/ui-improve/0-overview.md`: the pick, and moving between the questions
a run asks.

Every proposed screen is shot at PC and phone width and checked by `impeccable detect` at both, so the pick shows
each card with what the detector found. Before any candidate is built the person can correct the proposal at the
pick and have its screens shot again, or step one question back: from the depth to the screens' pick, or from the
direction to the depth.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack

from fastapi import HTTPException
from pydantic import BaseModel

from . import refactor, ui_improve, ui_scan
from .query import current_repo

SHOWN = 30   # a card's findings kept for the pick, Floor first


def _publish(w, previews, card):
    parts = card["parts"]
    card["pictures"] = {width: p["picture"] for width, p in parts.items() if "picture" in p}
    if picture := card["pictures"].get(str(ui_improve.SEEN[0])):
        card["picture"] = picture
    card["errors"] = list(dict.fromkeys(e for p in parts.values() for e in p.get("errors", [])))[:3]
    card["findings"] = ui_improve.merged([f for p in parts.values() for f in p.get("findings", [])])[:SHOWN]
    card["fault"] = next((p["fault"] for p in parts.values() if p.get("fault")), "")
    w.note(previews=previews)


def _failure(part, exc):
    if isinstance(exc, refactor.Stop) and exc.reason not in ("ready", "detect"):
        raise exc
    part["fault"] = exc.detail if isinstance(exc, refactor.Stop) else (str(exc) or type(exc).__name__)[:400]


def _batch(w, path, url, route, jobs, previews, card):
    # Only the CLI runs off-thread. Keep each captured tab alive and alone on its own DevTools port.
    with ExitStack() as pages, ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        pending = {}
        for browser, width, picture in jobs:
            if w.halt.is_set():
                raise refactor.Stop("cancelled")
            part = card["parts"].setdefault(str(width), {})
            part.pop("fault", None)
            try:
                _, errors, wide = pages.enter_context(ui_improve.captured(browser, url, route, width, picture))
            except Exception as exc:
                _failure(part, exc)
                _publish(w, previews, card)
                continue
            part.update(picture=str(picture), errors=list(dict.fromkeys(errors))[:3],
                        findings=ui_improve.page_findings(errors, wide, width)[:SHOWN])
            _publish(w, previews, card)
            try:
                port = ui_scan.port(browser)
                actual, _ = ui_improve.viewport(route, width)
                pending[pool.submit(ui_improve.detected, path, port, actual, halt=w.halt)] = part
            except Exception as exc:
                _failure(part, exc)
                _publish(w, previews, card)
        for future in as_completed(pending):
            part = pending[future]
            try:
                part["findings"] = ui_improve.merged(part["findings"] + future.result())[:SHOWN]
                part["done"] = True
            except Exception as exc:
                _failure(part, exc)
            _publish(w, previews, card)


def previewed(w: ui_improve.Worker, run: dict) -> dict:
    """Publish each capture, then its findings. A resume only owes missing or failed widths."""
    folder = ui_improve.folder_of(w.repo.name, w.rid) / "previews"
    folder.mkdir(parents=True, exist_ok=True)
    previews = run.get("previews") or {"screens": []}
    previews["fault"] = ""
    cards = previews["screens"]
    path = ui_improve.checkout(w, run)
    try:
        with ui_improve.launched(w, path, run["proposed"]) as (browser, url), ExitStack() as extra:
            second = None
            for n, route in enumerate(run["proposed"]["routes"], 1):
                if w.halt.is_set():
                    raise refactor.Stop("cancelled")
                w.phase = f"preview {route['name']}"
                if len(cards) < n:
                    cards.append({"name": route["name"], "parts": {}})
                card = cards[n - 1]
                widths = ui_improve.SEEN[:1] if route.get("size") else ui_improve.SEEN
                todo = []
                for width in widths:
                    picture = folder / f"{n}-{width}.png"
                    part = card["parts"].get(str(width), {})
                    if not part.get("done") or not picture.is_file():
                        part.pop("done", None)
                        todo.append((width, picture))
                if len(todo) == 2 and ui_scan.parallel():
                    if second is None:
                        try:
                            second = ui_scan.browser(browser.browser_type)
                            extra.callback(second.close)
                        except Exception:  # A second browser is optional.
                            second = None
                    if second:
                        _batch(w, path, url, route, [(browser, *todo[0]), (second, *todo[1])], previews, card)
                        continue
                for job in todo:
                    _batch(w, path, url, route, [(browser, *job)], previews, card)
    except refactor.Stop as exc:
        if exc.reason != "app":
            raise
        previews["fault"] = exc.detail
    if w.halt.is_set():
        raise refactor.Stop("cancelled")
    return w.note(previews=previews, origin=str(w.repo.resolve()), preview_base=run.get("base"),
                  phase="confirm", state="waiting")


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
        previous = run.get("previews") or {}
        unchanged = proposed == run.get("proposed")
        retry = unchanged and any(s.get("fault") and s.get("parts") for s in previous.get("screens", []))
        run = ui_improve.update(repo.name, rid, proposed=proposed, previews=previous if retry else None,
                                reused_profile=run.get("reused_profile") if unchanged else None,
                                preview_base=None, phase="preview", state="stopped")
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
