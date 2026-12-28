"""ui_variants — step 6 of `docs/plans/ui-improve/0-overview.md`, Live B: three variants of one element a person
picked on a candidate's running screen.

The picker the live relay puts into the page (`ui_pick.js`) hands the card the clicked element. With a named move
and optional text, the builder makes three variants of it, each its own turn from the candidate's commit and each a
commit outside its branch. The card switches the live worktree between them, so the frame shows each as the dev
server reloads. The one the person accepts goes onto the candidate's branch as its next round: shot and held to the
kept record like any other. The others are given up.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, Field

from . import refactor, specs, ui_actions, ui_candidates, ui_improve, ui_live, ui_roles, ui_sessions
from .query import current_repo

COUNT = 3


def variant_text(run: dict, screen: dict, item: dict, kept: dict, k: int | None, made: list[dict]) -> str:
    v, c = item["variants"], run["candidates"]
    e = v["element"]
    whole = e.get("count", 0) >= 3
    it = "those elements" if whole else "that element"
    change = (f"Move {it} to where the task needs {'them' if whole else 'it'}, and change only what the move needs"
              if v["move"] == "move" else f"Change {it}, and only what {'they need' if whole else 'it needs'}")
    return (f"Make {'three variants' if k is None else f'variant {k} of {COUNT}'} of {'a run of like elements' if whole else 'one element'} of candidate "
            f"{item['id']} on {ui_candidates.where([screen])}. "
            "This worktree holds the candidate as it stands.\n\n"
            f"Identity, which it keeps: {c['identity']}\n\n"
            + (f"The person picked a whole run of {e['count']} like elements on the running screen, the rows of a list "
               f"or the buttons of a group, found by `{e['selector']}`; change them all alike, as one. The one they "
               "right-clicked" if whole else "The person picked this element on the running screen")
            + f": `<{e['tag']}>`" + ("" if whole else f" at `{e['selector']}`")
            + (f", reading \"{e['text']}\"" if e["text"] else "") + f". Its markup begins:\n\n```html\n{e['html']}\n```\n\n"
            f"Their direction, the move `{v['move']}`: {ui_candidates.MOVES[v['move']]}"
            + (f"\n\nTheir note: {v['text']}" if v["text"] else "")
            + ("\n\nThe variants made already, each a different take; make this one clearly unlike them:\n\n"
               + "\n".join(f"{m['k']}. {m['summary']}" for m in made) if made else "")
            + f"\n\n{change} around {'them' if whole else 'it'}, in the source of this worktree.\n\n"
            + ui_candidates.held_each({screen["name"]: kept}, run, [screen]) + "\n\n" + (ui_candidates.BLOCK if k else ""))


def varied(w: ui_improve.Worker, run: dict, item: dict, path: Path) -> tuple[dict, dict]:
    """Each variant still to make: a turn from the candidate's commit, its commit off the branch. The worktree ends
    on the first, for the frame."""

    if item.get("mockups"):
        return mockup_variants(w, run, item, path)
    screens, v = ui_candidates.screens_of(run), item["variants"]
    # The screen the element was picked on; a pick from before several screens is on the first.
    screen = next((s for s in screens if s["name"] == v.get("screen")), screens[0])
    kept = json.loads((ui_improve.folder_of(w.repo.name, w.rid) / "kept.json").read_text(encoding="utf-8"))
    kept = kept.get(screen["name"], {}).get(str(ui_improve.KEPT_AT), {})
    shots = ui_candidates.views(item, screens)[screen["name"]]["shots"]
    images = tuple(Path(shots[str(width)]) for width in ui_improve.SEEN)
    made = list(v["items"])
    marks = run["candidates"].get("marks")   # a variant folds only its own screen's actions
    if marks is not None:
        ids = {str(a["id"]) for a in ui_actions.of(screen)}
        marks = {k: m for k, m in marks.items() if k in ids}
    for k in range(len(made) + 1, COUNT + 1):
        refactor.git(path, "checkout", "-q", "--detach", item["commit"])
        task, problem = variant_text(run, screen, item, kept, k, made), ""
        for _ in range(2):   # a turn that changed nothing goes back once with that said
            value = ui_improve.asked(w, run, f"variant {item['id']}.{k}", task + problem, "ui-candidate",
                                     lambda value: ui_candidates.candidate_shape(value, ui_candidates.counted(screens),
                                                                                 marks),
                                     images, where=path, system=ui_candidates.LEGACY_BUILDER, write=True,
                                     tools=ui_candidates.TOOLS)
            commit, _ = ui_candidates.committed(path, item)
            if commit:
                break
            problem = "\n\nYou already tried this and the source did not change: change it this time.\n"
        else:   # the variants made so far stay; `[재개]` makes this one again
            raise refactor.Stop("variant", f"변형 {k} 의 두 턴이 모두 소스를 바꾸지 않았다 — [재개] 하면 다시 만든다")
        made.append({"k": k, "commit": commit, "summary": value["summary"], "label": value["label"],
                     "answers": value["answers"], **({"folded": value["folded"]} if "folded" in value else {})})
        run, item = ui_candidates.put(w, run, item, variants={**v, "items": made})
    refactor.git(path, "checkout", "-q", "--detach", made[0]["commit"])
    return ui_candidates.put(w, run, item, state="done", variants={**v, "items": made, "shown": 1})


def parse_batched_variants(said: str, original: str, screen: dict, run: dict) -> list[dict]:
    from . import ui_mockups

    try:
        values = json.loads(refactor.block("ui-variants", said))
    except (refactor.Stop, ValueError):
        return []
    if not isinstance(values, list):
        return []
    marks = run["candidates"].get("marks")
    if marks is not None:
        ids = {str(a["id"]) for a in ui_actions.of(screen)}
        marks = {key: value for key, value in marks.items() if key in ids}
    out, seen = [], {original}
    for value in values:
        try:
            k = value["k"]
            if type(k) is not int or k not in range(1, COUNT + 1) or any(v["k"] == k for v in out):
                continue
            patches = value.get("patches")
            html = ui_mockups.apply_patch(original, patches, screen["name"]) if isinstance(patches, list) and patches else value["html"]
            if not isinstance(html, str) or html in seen or not re.search(r"<(?:html\b|!doctype\b|body\b)", html, re.I):
                continue
            meta = ui_candidates.candidate_shape(value, ui_candidates.counted(ui_candidates.screens_of(run)), marks)
            out.append({"k": k, "html": html, **meta})
            seen.add(html)
        except (KeyError, TypeError, ValueError):
            continue
    return out


def mockup_variants(w, run: dict, item: dict, path: Path) -> tuple[dict, dict]:
    from . import ui_mockups

    screens, v = ui_candidates.screens_of(run, item), item["variants"]
    screen = next((s for s in screens if s["name"] == v.get("screen")), screens[0])
    current = ui_mockups.read_mockups(item)
    original, made = current[screen["name"]], list(v["items"])
    folder = ui_improve.folder_of(w.repo.name, w.rid) / "candidates" / str(item["id"]) / "variants"
    folder.mkdir(parents=True, exist_ok=True)
    def save(value):
        nonlocal run, item
        k, html = value.pop("k"), value.pop("html")
        file = folder / f"{k}.html"
        file.write_text(html, encoding="utf-8")
        made.append({"k": k, "mockup": str(file), "mockups": {**item["mockups"], screen["name"]: str(file)}, **value})
        made.sort(key=lambda x: x["k"])
        run, item = ui_candidates.put(w, run, item, variants={**v, "items": made})

    if not made:
        task = variant_text(run, screen, item, {}, None, []).replace("in the source of this worktree", "in the HTML mockup")
        task += ("\nReturn one ui-variants JSON fence containing three distinct items, k 1, 2 and 3: "
                 "restrained, balanced and bold. Each has label, summary, answers, folded and patches "
                 "(an array of target and replacement), or html only if necessary.\n")
        task += f"\nCurrent screen `{screen['name']}`:\n```html\n{original}\n```"
        w.phase = "variants"
        slot, role = ui_roles.resolve(run, ui_roles.slot_for(w.phase))
        effort = ui_sessions.refine_effort(role, deep=v.get("deep", False))
        system = ui_candidates.BUILDER.split("\nEnd with one fence per screen:", 1)[0] + "\n\n" + ui_improve.GUIDES
        said = refactor.turn(w, run, task, system, path, write=False, tools="", effort=effort,
                             role=role, role_slot=slot, isolated=ui_sessions.isolated_for(role),
                             git_check=False, session_key=(w.repo.name, w.rid, item["id"]))
        for value in parse_batched_variants(said, original, screen, run):
            save(value)

    def generate(k, base_run, base_item, base_made, earlier):
        child = w.child(base_run)
        try:
            task = ui_mockups.revised(variant_text(base_run, screen, base_item, {}, k, base_made).replace(
                "in the source of this worktree", "in the HTML mockup"), [screen], base_item) + (
                    f"\nUse style direction {k}: " + ("restrained", "balanced", "bold")[k - 1])
            for _ in range(2):
                value = ui_mockups.generated(child, base_run, base_item, [screen], task, path)
                html = value.pop("html")[screen["name"]]
                if html != original and html not in earlier:
                    return {"k": k, "html": html, **value}
                task += "\nThe HTML was identical to the original or another variant. Make a distinct change.\n"
            raise refactor.Stop("variant", f"변형 {k}이 달라지지 않았다 — [재개] 하면 다시 만든다")
        finally:
            w.collect(child)

    missing = [k for k in range(1, COUNT + 1) if not any(m["k"] == k for m in made)]
    if missing:
        base_made, base_run, base_item = list(made), run, item
        base_earlier = [Path(m["mockup"]).read_text(encoding="utf-8") for m in base_made]
        with ThreadPoolExecutor(max_workers=COUNT) as pool:
            try:
                futures = [pool.submit(generate, k, base_run, base_item, base_made, base_earlier) for k in missing]
                for future in as_completed(futures):
                    value = future.result()
                    earlier = [Path(m["mockup"]).read_text(encoding="utf-8") for m in made]
                    if value["html"] in earlier:
                        value = generate(value["k"], run, item, list(made), earlier)
                    save(value)
            except BaseException:
                w.cancel()
                raise
    return ui_candidates.put(w, run, item, state="done", variants={**v, "items": made, "shown": 1})


def clear_mockup_variants(repo: Path, rid: str, cid: int) -> None:
    folder = ui_improve.folder_of(repo.name, rid) / "candidates" / str(cid) / "variants"
    shutil.rmtree(folder, ignore_errors=True)


# -- The routes ----------------------------------------------------------------

class Element(BaseModel):
    tag: str = Field(min_length=1, max_length=40)
    selector: str = Field(min_length=1, max_length=400)
    text: str = Field(default="", max_length=200)
    html: str = Field(default="", max_length=1000)
    count: int = Field(default=0, ge=0, le=1000)   # 3 or more: `selector` finds a whole run of like elements


class Ask(BaseModel):
    element: Element
    move: str
    text: str = Field(default="", max_length=600)
    screen: str = ""   # the picked screen the element is on; empty is the first
    deep: bool = False


def picked(repo: Path, rid: str, cid: int) -> tuple[dict, dict, Path]:
    """A finished candidate whose live worktree is up, under `_files`: `(run, item, worktree)`."""

    run, item = ui_candidates.finished(repo, rid, cid)
    if not item.get("mockups") and (paths := {name: view["mockup"] for name, view in item.get("views", {}).items()
                                            if view.get("mockup")}):
        item = {**item, "mockups": paths}
    if not item.get("mockups") and (not ui_live.held(rid, cid) or ui_live.status()["state"] != "ready"):
        raise HTTPException(409, "이 후보의 [실시간 보기] 를 켠 뒤에 한다")
    return run, item, ui_candidates.place(repo, rid, item)


def changed(repo: Path, rid: str, run: dict, item: dict) -> dict:
    c = run["candidates"]
    return ui_improve.update(repo.name, rid, candidates={
        **c, "items": [item if i["id"] == item["id"] else i for i in c["items"]]})


@ui_improve.router.post("/api/ui/runs/{rid}/candidates/{cid}/variants")
def ask(rid: str, cid: int, body: Ask) -> dict:
    """Three variants of the element picked on the live screen, made one after another in the live worktree."""

    if body.move not in ui_candidates.MOVES:
        raise HTTPException(400, f"동작은 {', '.join(ui_candidates.MOVES)} 중 하나다")
    repo = current_repo()
    ui_candidates.stale(repo, *ui_candidates.finished(repo, rid, cid))
    with ui_improve._files:
        run, item, _ = picked(repo, rid, cid)
        if item.get("mockups") and (body.screen or ui_candidates.screens_of(run)[0]["name"]) not in item["mockups"]:
            raise HTTPException(409, "먼저 이 화면을 만들어 주세요.")
        if item.get("variants"):
            raise HTTPException(409, "변형 하나를 채택하거나 그만둔 뒤에 다시 만든다")
        if body.screen and body.screen not in ui_improve.picked(run):
            raise HTTPException(400, "고른 화면 위의 요소만 바꾼다")
        variants = {"element": body.element.model_dump(), "move": body.move, "text": body.text.strip(), "items": [],
                    "shown": None, "screen": body.screen or ui_candidates.screens_of(run)[0]["name"], "deep": body.deep}
        item = {**item, "state": "variants", "variants": variants}
        c = run["candidates"]
        run = ui_improve.update(repo.name, rid, state="stopped", phase="build", stopped=None, candidates={
            **c, "items": [item if i["id"] == cid else i for i in c["items"]]})
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)


@ui_improve.router.post("/api/ui/runs/{rid}/candidates/{cid}/variants/discard")
def discard(rid: str, cid: int) -> dict:
    """The variants given up; a live worktree goes back to the candidate as it was."""

    repo = current_repo()
    with ui_improve._files:
        run, item = ui_candidates.finished(repo, rid, cid)
        path = ui_candidates.place(repo, rid, item)
        if item.get("mockups"):
            clear_mockup_variants(repo, rid, cid)
        elif item.get("commit") and ui_live.held(rid, cid) and path.exists():
            back = specs.sh(["git", "checkout", "-q", ui_candidates.branch_of(rid, item)], path, 60)
            if back.returncode:   # the variants stay, so the frame and the record still agree
                raise HTTPException(409, f"후보로 되돌리지 못했다 — 작업트리의 바뀐 파일을 치운 뒤 다시 한다: "
                                         f"{specs.said(back)[-300:]}")
        result = changed(repo, rid, run, {**item, "variants": None})
    ui_sessions.invalidate(repo.name, rid, cid)
    return result


def chosen(item: dict, k: int) -> dict:
    found = next((m for m in (item.get("variants") or {}).get("items", []) if m["k"] == k), None)
    if found is None or len(item["variants"]["items"]) < COUNT:
        raise HTTPException(409, "다 만들어진 변형만 고른다")
    return found


@ui_improve.router.post("/api/ui/runs/{rid}/candidates/{cid}/variants/{k}")
def show(rid: str, cid: int, k: int) -> dict:
    """Variant `k` in the live worktree: the frame shows it as the dev server reloads."""

    repo = current_repo()
    with ui_improve._files:
        run, item, path = picked(repo, rid, cid)
        one = chosen(item, k)
        if not item.get("mockups"):
            refactor.git(path, "checkout", "-q", "--detach", one["commit"])
        return changed(repo, rid, run, {**item, "variants": {**item["variants"], "shown": k}})


@ui_improve.router.post("/api/ui/runs/{rid}/candidates/{cid}/variants/{k}/accept")
def accept(rid: str, cid: int, k: int) -> dict:
    """Variant `k` onto the candidate's branch as its next round, shot and checked; the others are given up."""

    repo = current_repo()
    ui_candidates.stale(repo, *ui_candidates.finished(repo, rid, cid))
    with ui_improve._files:
        run, item, path = picked(repo, rid, cid)
        one, v = chosen(item, k), item["variants"]
        if item.get("mockups") and not item.get("visual_review"):
            from . import ui_mockups

            screens = ui_candidates.screens_of(run)
            screen = next((s for s in screens if s["name"] == v.get("screen")), screens[0])
            html = ui_mockups.read_mockups(one)
            expected = len(item.get("rounds", [])), one.get("mockup")
        else:
            if item.get("mockups"):
                # Reuse the resumable capture worker. A model turn must not run in the accept request.
                item = {**item, "mockups": one["mockups"], "mockup_screens": [v["screen"]]}
            else:
                refactor.git(path, "checkout", "-q", ui_candidates.branch_of(rid, item))
                refactor.git(path, "merge", "-q", "--ff-only", one["commit"])
                item = {**item, "from": item["commit"], "commit": one["commit"]}
            where = f"`<{v['element']['tag']}>` {v['element']['selector']}"
            request = {"text": f"{v['move']}{': ' + v['text'] if v['text'] else ''} — {where}", "pins": [],
                       "element": v["element"]}
            item = {**item, "state": "built", "summary": one["summary"],
                    "label": one.get("label", ""), "answers": one["answers"], "request": request, "variants": None, "problems": []}
            if "folded" in one:   # the variant's screen's folded actions, as it left them; the other screens' stay
                screen = next((s for s in ui_candidates.screens_of(run) if s["name"] == v.get("screen")),
                              ui_candidates.screens_of(run)[0])
                item["folded"] = ui_actions.refolded(item.get("folded") or [], one["folded"], screen)
            c = run["candidates"]
            run = ui_improve.update(repo.name, rid, state="stopped", phase="build", stopped=None, candidates={
                **c, "items": [item if i["id"] == cid else i for i in c["items"]]})
    if item.get("mockups") and not item.get("visual_review"):
        return accept_mockup(repo, run, item, one, screen, html, expected)
    if item.get("visual_review"):
        ui_sessions.invalidate(repo.name, rid, cid)
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)


def accept_mockup(repo: Path, run: dict, item: dict, one: dict, screen: dict, html: dict, expected: tuple) -> dict:
    from . import ui_mockups

    rid, cid, v = run["id"], item["id"], item["variants"]
    folder = ui_improve.folder_of(repo.name, rid) / "candidates" / str(cid)
    staging = Path(tempfile.mkdtemp(prefix=".accept-", dir=folder))
    final = folder / str(expected[0])
    try:
        accepted = {**item, **{key: one[key] for key in ("summary", "label", "answers")}, "variants": None,
                    "folded": ui_actions.refolded(item.get("folded") or [], one.get("folded") or [], screen),
                    "request": {"text": f"{v['move']}: {v['text']}", "pins": [], "element": v["element"]},
                    "mockups": ui_mockups.write_mockups(run, html, staging)}
        done, saved_round = ui_mockups.captured_round(ui_improve.Worker(repo, run), run, accepted, staging, [screen])
        with ui_improve._files:
            try:
                latest, current, _ = picked(repo, rid, cid)
                current_variant = chosen(current, one["k"])
            except HTTPException as exc:
                raise HTTPException(409, "그사이 후보 상태가 바뀌었다 — 다시 확정해라") from exc
            if len(current.get("rounds", [])) != expected[0] or current_variant.get("mockup") != expected[1] or final.exists():
                raise HTTPException(409, "그사이 후보 상태가 바뀌었다 — 다시 확정해라")
            staging.rename(final)
            paths = {name: str(final / Path(path).relative_to(staging)) for name, path in done["mockups"].items()}
            for name, view in done["views"].items():
                shots = {width: str(final / Path(path).relative_to(staging)) if Path(path).is_relative_to(staging) else path
                         for width, path in view["shots"].items()}
                done["views"][name] = {**view, "mockup": paths[name], "shots": shots}
            first = ui_candidates.screens_of(run)[0]["name"]
            done.update(mockups=paths, shots=done["views"][first]["shots"])
            saved_round.update(done)
            saved = {**current, **accepted, **done, "state": "done", "mockup_screens": None,
                     "rounds": [*current.get("rounds", []), saved_round]}
            result = changed(repo, rid, latest, saved)
            clear_mockup_variants(repo, rid, cid)
        ui_sessions.invalidate(repo.name, rid, cid)
        return result
    finally:
        shutil.rmtree(staging, ignore_errors=True)
