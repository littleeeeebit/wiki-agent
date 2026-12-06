"""ui_candidates — step 2 of `docs/plans/ui-improve/0-overview.md`: candidates for one diagnosed screen.

A diagnosed run's person picks a screen and a depth. A read-only turn writes the screen's identity sentence and
picks three different primary axes; then, one at a time, each candidate is built on its own branch from the run's
base commit in its own worktree by a turn with read and edit tools and no shell. The server commits what the turn
left (test files put back), starts that worktree's app, shoots the screen at every width, and holds it to the
kept record: an element a script or a test reads that went missing or empty sends the same candidate back to be
repaired, as often as it takes, and nothing is refused. A candidate is a preview of its axis; the person may ask
for another on any axis or named move. Its record is the manifest the screen reads: base and candidate commits,
the shots by width, the findings it answers, the files it changed and the structural changes among them.

Step 3: the person revises a finished candidate with text and numbered pins on its pictures. The request is the
candidate's next round, a commit on the same branch built, shot and held as the first was; each round is kept, as
a checkpoint, with its commit, shots and request.

The phases join `ui_improve.PHASES`, so `[재개]`, the stop and a restart work as they do for the diagnosis.
"""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path

from fastapi import HTTPException
from typing import Literal

from pydantic import BaseModel, Field

from common import worktree_home

from . import refactor, specs, ui_improve
from .query import ROOT, current_repo

AXES = {
    "hierarchy": "what reads first, second and last: size, weight and position of the screen's parts",
    "layout": "where the parts sit: the grid, the columns, alignment and the order of regions",
    "typography": "the type system: families, a size scale, weights, line height and measure",
    "colour": "the colour strategy: surfaces, contrast, one accent used for meaning, not decoration",
    "density": "how much fits: spacing rhythm, padding and the gaps between groups",
    "decomposition": "how the screen is cut into parts: which groups merge, split or fold away",
}
MOVES = {
    "quieter": "tone everything down: fewer colours, borders and weights, so the content leads",
    "bolder": "commit to a stronger contrast of size and weight where the screen's main task is",
    "distill": "take away what does not help the task: redundant labels, wrappers, decoration",
    "typeset": "set the text well: scale, line length, spacing, alignment, nothing else",
}
PRESETS = {**AXES, **MOVES}
DEPTHS = {
    "polish": "change only what the findings name; the layout and the system stay",
    "restyle": "the layout stays; the visual system (type, colour, spacing, surfaces) may change",
    "full": "the composition may change too; the content, the wiring and the brand stay",
}
TOOLS = "Read,Glob,Grep,Edit,Write"
TESTS = re.compile(r"(^|/)(tests?|__tests__|e2e|specs?)/|\.(test|spec)\.[^/]+$")
BUILDER = (ROOT / "tool/prompts/ui-builder.md").read_text(encoding="utf-8")


def identity_shape(value) -> dict:
    if not isinstance(value, dict) or not isinstance(value.get("identity"), str) or not value["identity"].strip():
        raise ValueError("`identity` 는 비지 않은 문장이어야 한다")
    axes = value.get("axes")
    if not isinstance(axes, list) or len(axes) != 3 or not all(isinstance(a, dict) for a in axes):
        raise ValueError("`axes` 는 세 개여야 한다")
    names = [a.get("axis") for a in axes]
    if any(n not in AXES for n in names) or len(set(names)) != 3:
        raise ValueError("축은 " + ", ".join(AXES) + " 가운데 서로 다른 셋이어야 한다")
    if not all(isinstance(a.get("brief"), str) and a["brief"].strip() for a in axes):
        raise ValueError("축마다 `brief` 가 있어야 한다")
    label = ui_improve._text
    return {"identity": value["identity"].strip()[:600],
            "label": label(value.get("label"), "label", ui_improve.LABEL),
            "axes": [{"axis": a["axis"], "brief": a["brief"].strip()[:800],
                      "label": label(a.get("label"), f"{a['axis']}.label", ui_improve.LABEL)} for a in axes]}


def candidate_shape(value, count: int) -> dict:
    if not isinstance(value, dict) or not isinstance(value.get("summary"), str) or not value["summary"].strip():
        raise ValueError("`summary` 가 있어야 한다")
    answers = value.get("answers", [])
    if not isinstance(answers, list) or not all(type(n) is int and 1 <= n <= count for n in answers):
        raise ValueError(f"`answers` 는 1..{count} 의 발견 번호여야 한다")
    return {"summary": value["summary"].strip()[:1200], "answers": sorted(set(answers)),
            "label": ui_improve._text(value.get("label"), "label", ui_improve.LABEL)}


# -- The texts -----------------------------------------------------------------

def screens_of(run: dict) -> list[dict]:
    """The screens picked to improve, as shot, in the order picked: every candidate changes them all."""

    shot = {s["name"]: s for s in run["screens"]}
    return [shot[n] for n in ui_improve.picked(run) if n in shot]


def views(item: dict, screens: list[dict]) -> dict:
    """A built candidate's `{screen: {shots, findings, kept}}`; one from before several screens holds its single
    screen's at the top."""

    return item.get("views") or {screens[0]["name"]: {"shots": item["shots"], "findings": item.get("findings", []),
                                                      "kept": item.get("kept", {})}}


def seen(screens: list[dict]) -> tuple[Path, ...]:
    return tuple(Path(s["shots"][str(width)]) for s in screens for width in ui_improve.SEEN)


def numbered(screens: list[dict]) -> str:
    """Every picked screen's findings, numbered as one list: a candidate answers them by these numbers."""

    many = len(screens) > 1
    return "\n".join(f"{n}. " + (f"[{s['name']}] " if many else "") + f"[{f['tier']}] {f['what']}"
                     + (f" — fix: {f['fix']}" if f.get("fix") else "")
                     for n, (s, f) in enumerate(((s, f) for s in screens for f in s["findings"]), 1)) or "(none)"


def where(screens: list[dict]) -> str:
    names = ", ".join(f"`{s['name']}` at `{s['path']}`" for s in screens)
    return ((f"the screen {names}, attached as it is now at " if len(screens) == 1 else
             f"the screens {names}, changed together, each attached as it is now at ")
            + " and ".join(f"{w}px" for w in ui_improve.SEEN))


def counted(screens: list[dict]) -> int:
    return sum(len(s["findings"]) for s in screens)


def identity_text(screens: list[dict], depth: str) -> str:
    return (f"Read {where(screens)}, and the source in this worktree.\n\n"
            "First write the identity: one sentence of what is actually on this screen and how it looks — its "
            "purpose, its type, its colour, its density — that every candidate must still match.\n\n"
            f"Then recommend the three primary axes that would most improve it at depth `{depth}` ({DEPTHS[depth]}), "
            "three different ones from the list below, best first; the person picks one to three of the six, so "
            "these are a recommendation:\n\n" + "\n".join(f"- `{k}`: {v}" for k, v in AXES.items())
            + "\n\nFor each, a brief of two or three sentences: what to change on this screen along that axis and "
            "why.\n\nThe diagnosis's findings:\n\n" + numbered(screens)
            + '\n\nEnd with a fenced block labelled `ui-identity`: {"identity": "...", "label": "...", "axes": '
            '[{"axis": "...", "label": "...", "brief": "..."}, ...]} with exactly three axes. '
            + ui_improve.LABELLED + "\n")


def held(kept: dict) -> str:
    must = {kind: sorted({k for k, _ in kept.get(kind, [])}) for kind in ui_improve.KINDS}
    return ("These stay on the page, each with its value or text (their wording may change):\n\n"
            + "\n".join(f"- {label}: {', '.join(must[kind]) or '(none)'}" for kind, label in ui_improve.KINDS.items()))


def held_each(kept: dict) -> str:
    """`held` for each picked screen, by name: `{screen: its kept record}`."""

    if len(kept) == 1:
        return held(next(iter(kept.values())))
    return "\n\n".join(f"On `{name}`: " + held(record) for name, record in kept.items())


BLOCK = ('End with a fenced block labelled `ui-candidate`: {"answers": [the numbers of the findings this candidate '
         'addresses], "label": "...", "summary": "what changed and why, two or three sentences, naming any file '
         'split, changed props or moved state"}. ' + ui_improve.LABELLED + '\n')


def build_text(run: dict, screens: list[dict], item: dict, kept: dict) -> str:
    c = run["candidates"]
    return (f"Build candidate {item['id']} for {where(screens)}.\n\n"
            f"Identity, which this candidate keeps: {c['identity']}\n\n"
            f"Depth `{c['depth']}`: {DEPTHS[c['depth']]}.\n\n"
            f"Axis `{item['preset']}`: {PRESETS[item['preset']]}. " + (item["brief"] or "") + "\n\n"
            "The diagnosis's findings, numbered:\n\n" + numbered(screens)
            + "\n\n" + held_each(kept) + "\n\nEdit the source in this worktree. " + BLOCK)


def revise_text(run: dict, screens: list[dict], item: dict, kept: dict) -> str:
    """A person's request on a finished candidate: their text, and each pin with its note; the pictures with the
    numbered pins drawn on them travel with the turn."""

    request, c = item["request"], run["candidates"]
    pins = "\n".join(f"{n}. on the {p['side']} picture" + (f" of `{p['screen']}`" if p.get("screen") else "")
                     + f" at {p['width']}px, {round(p['x'] * 100)}% across and "
                     f"{round(p['y'] * 100)}% down: {p['note'] or '(no note; see the request)'}"
                     for n, p in enumerate(request["pins"], 1))
    return (f"Revise candidate {item['id']} of {where(screens)}. This worktree holds it as it stands; the before "
            "picture is the screen before any candidate.\n\n"
            f"Identity, which it keeps: {c['identity']}\n\nIts axis `{item['preset']}`: {PRESETS[item['preset']]}. "
            f"Its last summary: {item.get('summary', '')}\n\n"
            "The person's request:\n\n" + (request["text"] or "(only the pins)")
            + ("\n\nTheir pins, numbered as drawn on the attached pictures:\n\n" + pins if pins else "")
            + "\n\nThe diagnosis's findings, numbered:\n\n" + numbered(screens)
            + "\n\n" + held_each(kept) + "\n\nChange the source in this worktree to do what they asked. " + BLOCK)


def rebuild_text(run: dict, screens: list[dict], item: dict, kept: dict, diff: str) -> str:
    """A candidate whose files changed on the base branch, which did not move onto the latest commit as it was."""

    asked = [r["request"]["text"] for r in item.get("rounds", []) if r.get("request") and r["request"]["text"]]
    return (f"Rebuild candidate {item['id']} of {where(screens)} on the latest code in this worktree. It was made on "
            "an older commit as the change below; the files it touched have changed since, so it does not apply as "
            "it is. Make the same change on this code, keeping what the latest code changed.\n\n"
            f"Identity, which it keeps: {run['candidates']['identity']}\n\nIts axis `{item['preset']}`: "
            f"{PRESETS[item['preset']]}. Its last summary: {item.get('summary', '')}\n\n"
            + ("The person's requests it went through:\n\n" + "\n".join(f"- {a}" for a in asked) + "\n\n"
               if asked else "")
            + f"The change on the older commit:\n\n```diff\n{diff}\n```\n\n" + held_each(kept) + "\n\n" + BLOCK)


def repair_text(item: dict) -> str:
    return ("\n\nYou already made a change for this, and it is not finished:\n\n"
            + "\n".join(f"- {p}" for p in item["problems"])
            + "\n\nFix that in this worktree and keep the rest of the change. End with the same `ui-candidate` "
            "block, for the candidate as it now stands.\n")


# -- The phases ----------------------------------------------------------------

def place(repo: Path, rid: str, item: dict) -> Path:
    return worktree_home(repo) / f"ui-cand-{rid}-{item['id']}"


def branch_of(rid: str, item: dict) -> str:
    return f"ui-improve/{rid}/{item['id']}-{item['preset']}"


def put(w: ui_improve.Worker, run: dict, item: dict, **fields) -> tuple[dict, dict]:
    c = run["candidates"]
    item = {**item, **fields}
    run = w.note(candidates={**c, "items": [item if i["id"] == item["id"] else i for i in c["items"]]})
    return run, item


def identified(w: ui_improve.Worker, run: dict) -> dict:
    screens, c = screens_of(run), run["candidates"]
    value = ui_improve.asked(w, run, "identity", identity_text(screens, c["depth"]), "ui-identity", identity_shape,
                             seen(screens))
    ui_improve.removed(w.repo, w.rid)
    # The person picks the axes (`picked`); the model's three are shown first, as its recommendation.
    return w.note(candidates={**c, "identity": value["identity"], "label": value["label"], "items": [],
                              "recommended": value["axes"]}, phase="presets", state="waiting")


def checkout(w: ui_improve.Worker, run: dict, item: dict) -> Path:
    """The candidate's worktree on its own branch from the run's base commit, with the checkout's install."""

    path, branch = place(w.repo, w.rid, item), branch_of(w.rid, item)
    if not path.exists():
        made = specs.sh(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], w.repo, 30).returncode == 0
        refactor.git(w.repo, "worktree", "add", *([str(path), branch] if made else ["-b", branch, str(path),
                                                                                    run["base"]]))
    ui_improve.installed(w.repo, path)
    return path


def drawn(w: ui_improve.Worker, screens: list[dict], item: dict, folder: Path) -> list[str]:
    """Each picture the person pinned, with its pins drawn on it as numbered dots, in `folder`. A pin names its
    screen; one from before several screens were picked is on the first."""

    from playwright.sync_api import sync_playwright

    first = screens[0]["name"]
    pins = [(n, {**p, "screen": p.get("screen") or first}) for n, p in enumerate(item["request"]["pins"], 1)]
    pictures = list(dict.fromkeys((p["screen"], p["side"], p["width"]) for _, p in pins))
    before, after = {s["name"]: s["shots"] for s in screens}, {k: v["shots"] for k, v in views(item, screens).items()}
    out = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            for n_picture, (name, side, width) in enumerate(pictures):
                w.phase = f"pins {name} {side} {width}"
                src = Path((before if side == "before" else after)[name][str(width)])
                dots = "".join(
                    f'<b style="left:{pin["x"] * 100}%;top:{pin["y"] * 100}%">{n}</b>' for n, pin in pins
                    if (pin["screen"], pin["side"], pin["width"]) == (name, side, width))
                page.set_content(
                    '<style>body{margin:0}div{position:relative;display:inline-block}img{display:block}'
                    'b{position:absolute;transform:translate(-50%,-50%);width:30px;height:30px;border-radius:50%;'
                    'background:#e11d48;color:#fff;border:3px solid #fff;font:700 17px sans-serif;display:flex;'
                    'align-items:center;justify-content:center;box-shadow:0 0 0 2px #000}</style><div><img src="'
                    f'data:image/png;base64,{base64.b64encode(src.read_bytes()).decode()}">{dots}</div>')
                picture = folder / (f"pins-{side}-{width}.png" if name == first else
                                    f"pins-{n_picture}-{side}-{width}.png")   # a screen's name is no file name
                page.locator("div").screenshot(path=str(picture))
                out.append(str(picture))
        finally:
            browser.close()
    return out


def kept_out(root: Path) -> str:
    """The exclude pathspec for the Cargo build folder handed on under `root`. Git refuses an `add` whose pathspec
    names an ignored folder by its literal start, an exclude included, and most projects ignore `target`
    (video-translate-overlay-2, 2026-12-06): `[t]arget` starts it with a class instead, and the root's own glob
    characters are made literal (a backslash, a POSIX name may hold one, quotes the next character to git)."""

    # A class for `[ * ?` (Git for Windows reads a backslash in a pathspec as a separator), a doubled backslash for one.
    prefix = re.sub(r"[\[*?\\]", lambda m: "\\\\" if m[0] == "\\" else f"[{m[0]}]",
                    (root / "target").as_posix()[:-len("target")])
    return f":(exclude,glob){prefix}[t]arget/**"


def committed(path: Path, item: dict) -> tuple[str, list[str]]:
    """What the turn left, committed on the candidate's branch: `(commit, test files put back)`; the commit is empty
    when nothing else changed."""

    refactor.git(path, "add", "-A", "--", ".", ":(exclude,glob)**/node_modules/**",
                 *(kept_out(p) for p in ui_improve.cargo_roots(path)))
    staged = refactor.git(path, "diff", "--cached", "--name-only").splitlines()
    back = [p for p in staged if TESTS.search(p)]
    for name in back:
        refactor.git(path, "reset", "-q", "--", name)
        if specs.sh(["git", "cat-file", "-e", f"HEAD:{name}"], path, 30).returncode == 0:
            refactor.git(path, "checkout", "HEAD", "--", name)
        else:
            (path / name).unlink(missing_ok=True)
    if len(back) == len(staged):
        return "", back
    n = len(item.get("rounds", []))
    refactor.git(path, "commit", "-q", "-m", f"ui-improve candidate {item['id']}: {item['preset']}"
                 + (f", round {n}" if n else ""))
    return refactor.git(path, "rev-parse", "HEAD"), back


def restored(w: ui_improve.Worker, run: dict, item: dict, path: Path) -> tuple[dict, dict]:
    """Back to round `back` as a new round: one commit reverting every round after it, so nothing conflicts and
    each earlier commit stays where it was."""

    back = item["rounds"][item["request"]["back"]]
    refactor.git(path, "revert", "--no-edit", "--no-commit", f"{back['commit']}..HEAD")
    committed(path, item)
    return put(w, run, item, state="built", commit=refactor.git(path, "rev-parse", "HEAD"),
               branch=branch_of(w.rid, item), summary=back["summary"], label=back.get("label", ""),
               answers=back["answers"])


def moved(w: ui_improve.Worker, run: dict, item: dict, path: Path) -> tuple[dict, dict]:
    """A candidate's commits since its old base, picked onto the run's new base; on a conflict, the builder
    rebuilds the change (`rebuild_text`)."""

    old = item["old"]
    if specs.sh(["git", "cherry-pick", f"{old['base']}..{old['commit']}"], path, 300).returncode:
        specs.sh(["git", "cherry-pick", "--abort"], path, 60)
        return put(w, run, item, state="revise")
    return put(w, run, item, state="built", commit=refactor.git(path, "rev-parse", "HEAD"),
               branch=branch_of(w.rid, item))


def built(w: ui_improve.Worker, run: dict) -> dict:
    """The next candidate not done, to the end: its turn, its commit, its shots, its kept check — repaired until
    nothing it must keep is lost."""

    c = run["candidates"]
    item = next((i for i in c["items"] if i["state"] not in ("done", "dropped")), None)
    if item is None:
        return w.note(phase="done", state="done")
    screens = screens_of(run)
    kept = json.loads((ui_improve.folder_of(w.repo.name, w.rid) / "kept.json").read_text(encoding="utf-8"))
    kept = {s["name"]: kept[s["name"]] for s in screens}
    at = {name: record[str(ui_improve.KEPT_AT)] for name, record in kept.items()}
    path = checkout(w, run, item)
    count = counted(screens)
    folder = ui_improve.folder_of(w.repo.name, w.rid) / "candidates" / str(item["id"]) / str(
        len(item.get("rounds", [])))
    folder.mkdir(parents=True, exist_ok=True)
    while item["state"] != "done":
        if item["state"] == "variants":   # a picked element's variants: commits off the branch, no round yet
            from . import ui_variants

            run, item = ui_variants.varied(w, run, item, path)
            continue
        if item["state"] == "restore":
            run, item = restored(w, run, item, path)
        if item["state"] == "rebuild":
            run, item = moved(w, run, item, path)
        if item["state"] in ("queued", "revise", "repair"):
            # A round's task travels with each of its turns, its repairs too: every turn is a fresh session.
            if item.get("old"):
                task, images = rebuild_text(run, screens, item, at, refactor.git(
                    path, "diff", item["old"]["base"], item["old"]["commit"])), seen(screens)
            elif item.get("request"):
                task = revise_text(run, screens, item, at)
                if item["request"]["pins"] and not item["request"].get("drawn"):
                    run, item = put(w, run, item, request={**item["request"], "drawn": drawn(w, screens, item, folder)})
                images = tuple(map(Path, item["request"].get("drawn") or (
                    v["shots"][str(s)] for v in views(item, screens).values() for s in ui_improve.SEEN)))
            else:
                task, images = build_text(run, screens, item, at), seen(screens)
            value = ui_improve.asked(w, run, f"build {item['id']}",
                                     task + (repair_text(item) if item["state"] == "repair" else ""),
                                     "ui-candidate", lambda v: candidate_shape(v, count), images, where=path,
                                     system=BUILDER, write=True, tools=TOOLS)
            commit, back = committed(path, item)
            head = refactor.git(path, "rev-parse", "HEAD")
            if head == item.get("from", run["base"]):
                run, item = put(w, run, item, state="repair", repairs=item["repairs"] + 1, problems=[
                    "화면 소스에 바뀐 것이 없다 — 요청대로 화면을 바꿔라"
                    + (f" (테스트 파일은 되돌렸다: {', '.join(back)})" if back else "")])
                continue
            run, item = put(w, run, item, state="built", commit=head, branch=branch_of(w.rid, item),
                            reverted=sorted({*item.get("reverted", []), *back}), **value)
        shot = {}
        with ui_improve.opened(w, path, run["profile"]) as take:
            for n, s in enumerate(screens):   # the first screen's pictures where one screen's always were
                sub = folder if n == 0 else folder / f"screen-{n + 1}"
                sub.mkdir(exist_ok=True)
                shot[s["name"]] = take(s, lambda width, sub=sub: sub / f"{width}.png")
        many = len(screens) > 1
        gone = list(dict.fromkeys((f"`{name}` " if many else "") + p for name, (_, _, record) in shot.items()
                                  for width in ui_improve.WIDTHS
                                  for p in ui_improve.lost(kept[name][str(width)], record[str(width)])))
        if gone:
            run, item = put(w, run, item, state="repair", repairs=item["repairs"] + 1,
                            problems=[f"지켜야 할 것을 잃었다: {p}" for p in gone])
            continue
        changes = refactor.git(path, "diff", "--name-status", "--find-renames", run["base"], "HEAD").splitlines()
        each = {name: {"shots": shots, "findings": found,
                       "kept": {k: len(v) for k, v in record[str(ui_improve.KEPT_AT)].items()}}
                for name, (shots, found, record) in shot.items()}
        top = each[screens[0]["name"]]   # the first screen's, at the top, where a card from before reads them
        done = {"shots": top["shots"], "findings": top["findings"], "views": each,
                "files": [line.split("\t")[-1] for line in changes],
                "structural": [line.replace("\t", " ") for line in changes if line[:1] in "ADR"]}
        # Each round is a checkpoint: its commit, its shots and what it was asked, kept for the card.
        rounds = [*item.get("rounds", []), {"n": len(item.get("rounds", [])), "commit": item["commit"],
                                            "summary": item["summary"], "label": item.get("label", ""),
                                            "answers": item["answers"],
                                            "request": item.get("request"), **done}]
        run, item = put(w, run, item, state="done", problems=[], rounds=rounds, old=None, **done, kept=top["kept"])
    from . import ui_live   # it reads this module's records

    if not ui_live.held(w.rid, item["id"]):   # a live dev server runs from it; it removes the worktree as it stops
        ui_improve.dropped(w.repo, path)
    return run


ui_improve.PHASES.update(identity=identified, build=built)


# -- The routes ----------------------------------------------------------------

class Pick(BaseModel):
    screens: list[str] = []
    screen: str = ""   # one, as a card from before several could be picked sends it
    depth: str = "polish"


class More(BaseModel):
    preset: str


class Axes(BaseModel):
    axes: list[str]


class Pin(BaseModel):
    side: Literal["before", "after"]
    width: int
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
    note: str = ""
    screen: str = ""   # which picked screen's picture; empty is the first


class Revision(BaseModel):
    text: str = ""
    pins: list[Pin] = []


def stale(repo: Path, run: dict, item: dict) -> None:
    """Refuses a candidate whose files changed on the run's base branch since its base commit, and records the
    latest commit, which `[최신에서 다시 만들기]` moves the run onto. Run outside `_files`: it fetches."""

    branch = run.get("branch") or "main"
    specs.sh(["git", "fetch", "-q", "origin", branch], repo, 120)   # offline, the local branch is the latest known
    tip = next((out.stdout.strip() for ref in (f"refs/remotes/origin/{branch}", f"refs/heads/{branch}")
                if not (out := specs.sh(["git", "rev-parse", "--verify", "--quiet", ref], repo, 30)).returncode), "")
    if not tip or tip == run["base"]:
        return
    changed = set(refactor.git(repo, "-c", "core.quotepath=off", "diff", "--name-only", run["base"], tip).splitlines())
    if files := sorted(changed & set(item.get("files", []))):
        ui_improve.update(repo.name, run["id"], stale={"tip": tip, "files": files})
        raise HTTPException(409, f"기준 브랜치 `{branch}` 에서 이 후보가 고친 파일이 바뀌었다 ({', '.join(files)}) — "
                                 "[최신에서 다시 만들기] 로 후보를 최신 위로 옮긴다")


def ready(repo: Path, rid: str) -> dict:
    run = ui_improve.mine(repo, rid)
    if run["state"] != "done":
        raise HTTPException(409, "진단이 끝난 뒤, 후보가 다 만들어진 뒤에만 시작한다")
    if (run.get("candidates") or {}).get("adopted"):
        raise HTTPException(409, "이 화면의 후보는 이미 채택했다")
    return run


def finished(repo: Path, rid: str, cid: int) -> tuple[dict, dict]:
    """A finished run and its candidate `cid`, built and not dropped."""

    run = ready(repo, rid)
    item = next((i for i in (run.get("candidates") or {"items": []})["items"] if i["id"] == cid), None)
    if item is None or item["state"] != "done":
        raise HTTPException(409, "다 만들어진 후보만 고친다")
    return run, item


@ui_improve.router.post("/api/ui/runs/{rid}/candidates")
def start(rid: str, body: Pick) -> dict:
    """Candidates for the picked screens of a finished diagnosis, changed together, at one depth."""

    repo = current_repo()
    names = body.screens or [body.screen]
    with ui_improve._files:
        run = ready(repo, rid)
        if run.get("candidates"):
            raise HTTPException(409, "이 진단에는 이미 후보가 있다")
        if not names or len(set(names)) != len(names) or not set(names) <= {s["name"] for s in run["screens"]} \
                or body.depth not in DEPTHS:
            raise HTTPException(400, "진단한 화면 하나 이상과 polish·restyle·full 가운데 하나를 골라라")
        run = ui_improve.update(repo.name, rid, state="stopped", phase="identity", stopped=None,
                                candidates={"screens": names, "depth": body.depth, "identity": "", "items": []})
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)


@ui_improve.router.put("/api/ui/runs/{rid}/candidates/axes")
def picked(rid: str, body: Axes) -> dict:
    """The person's one to three axes for the picked screen; a candidate each, built in the order picked. An axis the
    identity turn recommended keeps its brief, another goes with its axis alone."""

    repo = current_repo()
    with ui_improve._files:
        run = ui_improve.mine(repo, rid)
        c = run.get("candidates") or {}
        if run["state"] != "waiting" or run["phase"] != "presets":
            raise HTTPException(409, "축을 고를 단계가 아니다")
        if not 1 <= len(body.axes) <= 3 or len(set(body.axes)) != len(body.axes) or not set(body.axes) <= set(AXES):
            raise HTTPException(400, "축은 " + ", ".join(AXES) + " 가운데 서로 다른 한~세 개다")
        told = {a["axis"]: a for a in c.get("recommended", [])}
        items = [{"id": n, "preset": axis, "brief": told.get(axis, {}).get("brief", ""),
                  "aim": told.get(axis, {}).get("label", ""), "state": "queued", "repairs": 0}
                 for n, axis in enumerate(body.axes, 1)]
        run = ui_improve.update(repo.name, rid, state="stopped", phase="build", stopped=None,
                                candidates={**c, "items": items})
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)


@ui_improve.router.post("/api/ui/runs/{rid}/candidates/more")
def more(rid: str, body: More) -> dict:
    """One more candidate on an axis or a named move none of this screen's candidates took."""

    repo = current_repo()
    with ui_improve._files:
        run = ready(repo, rid)
        c = run.get("candidates")
        if not c or not c["items"]:
            raise HTTPException(409, "먼저 후보 셋을 만든다")
        if body.preset not in PRESETS or body.preset in {i["preset"] for i in c["items"]}:
            raise HTTPException(400, "아직 쓰지 않은 축이나 동작을 골라라")
        item = {"id": len(c["items"]) + 1, "preset": body.preset, "brief": "", "state": "queued", "repairs": 0}
        run = ui_improve.update(repo.name, rid, state="stopped", phase="build", stopped=None,
                                candidates={**c, "items": [*c["items"], item]})
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)


@ui_improve.router.post("/api/ui/runs/{rid}/candidates/{cid}/revise")
def revise(rid: str, cid: int, body: Revision) -> dict:
    """The person's request on a finished candidate — text, pins on its before or after pictures, or both — as the
    next round: a commit on the candidate's branch, shot and checked as the first was."""

    repo = current_repo()
    stale(repo, *finished(repo, rid, cid))
    with ui_improve._files:
        run, item = finished(repo, rid, cid)
        c = run["candidates"]
        if item.get("variants"):   # the live worktree stands on one of them, off the branch
            raise HTTPException(409, "변형 하나를 채택하거나 그만둔 뒤에 고친다")
        if not body.text.strip() and not body.pins:
            raise HTTPException(400, "요청 글을 적거나 그림에 핀을 찍어라")
        if any(p.width not in ui_improve.WIDTHS or p.screen and p.screen not in ui_improve.picked(run)
               for p in body.pins):
            raise HTTPException(400, "핀은 찍은 폭의 그림 위에 있어야 한다")
        request = {"text": body.text.strip(), "pins": [{**p.model_dump(), "note": p.note.strip()} for p in body.pins]}
        item = {**item, "state": "revise", "from": item["commit"], "request": request, "problems": []}
        run = ui_improve.update(repo.name, rid, state="stopped", phase="build", stopped=None, candidates={
            **c, "items": [item if i["id"] == cid else i for i in c["items"]]})
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)
