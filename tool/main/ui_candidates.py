"""ui_candidates — step 2 of `docs/plans/ui-improve/0-overview.md`: candidates for one diagnosed screen.

A diagnosed run's person picks screens and a depth. A read-only turn with web search writes each screen's purpose,
what the depth holds, and two composition concepts with the original reference pages they draw on; the server
shoots those pages at PC and phone width, and the person confirms. Then, one at a time, each concept is built on
its own branch from the run's base commit in its own worktree by a turn with read and edit tools and no shell; the
second builder sees the first candidate's pictures and must arrive at a different composition. The server commits
what the turn left (test files put back), starts that worktree's app, shoots the screen at every width, and holds
it to the kept record: an element a script or a test reads that went missing or empty sends the same candidate
back to be repaired, as often as it takes, and nothing is refused. The person may ask for another concept, whose
builder sees every earlier one. Its record is the manifest the screen reads: base and candidate commits, the shots
by width, the findings it answers, the files it changed and the structural changes among them.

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

from . import refactor, specs, ui_actions, ui_improve, ui_refine
from .query import ROOT, current_repo

# What a candidate from before the concepts moved along: one axis each. Its revisions still read it.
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
    "move": "put it elsewhere on the screen, where the task needs it: first, or beside what it acts on",
}
PRESETS = {**AXES, **MOVES}
DEPTHS = {
    "polish": "hold the screen's look (its palette, type scale and components) and change only what the findings "
              "name; if the composition itself is wrong, say so in the summary instead of rebuilding it",
    "recompose": "hold only the colour palette; the composition, the grouping, the type and the spacing are all "
                 "yours to change",
    "fresh": "hold only each screen's purpose; the palette, the type and the composition are all yours to set",
}
OLD = {"restyle": "recompose", "full": "fresh"}   # a run recorded before the depths were renamed
TOOLS = "Read,Glob,Grep,Edit,Write"
SEARCH = "Read,Glob,Grep,WebSearch,WebFetch"   # the concept turn finds its references on the web
CONCEPTS = 2
TESTS = re.compile(r"(^|/)(tests?|__tests__|e2e|specs?)/|\.(test|spec)\.[^/]+$")
BUILDER = (ROOT / "tool/prompts/ui-builder.md").read_text(encoding="utf-8") + "\n\n" + ui_improve.GUIDES
SIZES = {"1440": (1440, 900), "375": (375, 812)}   # a reference page at PC and phone, one screenful each


def depth_of(name: str) -> str:
    return OLD.get(name, name)


def concept_shape(value, names: list[str], actions: list[dict] | None = None) -> dict:
    """Each picked screen's purpose, what the depth holds, two different concepts, each with one or two original
    reference pages (`http(s)` addresses the server opens), and, given the screens' `actions`, a mark for each."""

    text = ui_improve._text
    if not isinstance(value, dict):
        raise ValueError("`ui-concepts` 는 객체다")
    purposes = value.get("purposes")
    said = {p.get("screen"): p.get("purpose") for p in purposes if isinstance(p, dict)} \
        if isinstance(purposes, list) else {}
    if set(said) != set(names):
        raise ValueError("`purposes` 는 고른 화면 " + ", ".join(names) + " 마다 하나씩이다")
    concepts = value.get("concepts")
    if not isinstance(concepts, list) or len(concepts) != CONCEPTS or not all(isinstance(c, dict) for c in concepts):
        raise ValueError(f"`concepts` 는 {CONCEPTS}개다")
    out = []
    for n, c in enumerate(concepts, 1):
        refs = c.get("references")
        if not isinstance(refs, list) or not 1 <= len(refs) <= 2 or not all(
                isinstance(r, dict) and re.fullmatch(r"https?://\S+", str(r.get("url", ""))) for r in refs):
            raise ValueError(f"{n}번째 컨셉의 `references` 는 http(s) 원본 주소 한두 개다")
        out.append({"name": text(c.get("name"), f"{n}.name", 60), "label": text(c.get("label"), f"{n}.label", ui_improve.LABEL),
                    "line": text(c.get("line"), f"{n}.line", 600), "pc": text(c.get("pc"), f"{n}.pc", 800),
                    "phone": text(c.get("phone"), f"{n}.phone", 800),
                    "references": [{"url": r["url"], "take": text(r.get("take"), f"{n}.take", 300)} for r in refs]})
    if len({c["name"] for c in out}) != len(out):
        raise ValueError("두 컨셉은 서로 다른 이름의 다른 구성이다")
    hold = value.get("hold", "")
    if not isinstance(hold, str) or len(hold) > 600:
        raise ValueError("`hold` 는 600자 이하의 글이다 (fresh 에서는 비워 둔다)")
    return {"purposes": [{"screen": s, "purpose": text(said[s], f"{s}.purpose", 300)} for s in names],
            "hold": hold.strip(), "label": text(value.get("label"), "label", ui_improve.LABEL), "concepts": out,
            **({} if actions is None else {"marks": ui_actions.marks_shape(value.get("marks", {}), actions)})}


def candidate_shape(value, count: int, marks: dict | None = None) -> dict:
    """The builder's block; with the run's `marks`, also the `hide` actions it folded (`folded`)."""

    if not isinstance(value, dict) or not isinstance(value.get("summary"), str) or not value["summary"].strip():
        raise ValueError("`summary` 가 있어야 한다")
    answers = value.get("answers", [])
    if not isinstance(answers, list) or not all(type(n) is int and 1 <= n <= count for n in answers):
        raise ValueError(f"`answers` 는 1..{count} 의 발견 번호여야 한다")
    return {"summary": value["summary"].strip()[:1200], "answers": sorted(set(answers)),
            "label": ui_improve._text(value.get("label"), "label", ui_improve.LABEL),
            **({} if marks is None else {"folded": ui_actions.folded_shape(value.get("folded"), marks)})}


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


def actions_listed(screens: list[dict]) -> str:
    many = len(screens) > 1
    return "\n".join(f"{a['id']}. " + (f"[{s['name']}] " if many else "") + a["do"]
                     for s in screens for a in ui_actions.of(s)) or "(none)"


def where(screens: list[dict]) -> str:
    names = ", ".join(f"`{s['name']}` at `{s['path']}`" for s in screens)
    return ((f"the screen {names}, attached as it is now at " if len(screens) == 1 else
             f"the screens {names}, changed together, each attached as it is now at ")
            + " and ".join(f"{w}px" for w in ui_improve.SEEN))


def counted(screens: list[dict]) -> int:
    return sum(len(s["findings"]) for s in screens)


def verdicts(screens: list[dict]) -> str:
    return "\n".join(f"- `{s['name']}`: composition " + ("wrong" if c["wrong"] else "sound") + f" — {c['why']}"
                     for s in screens if (c := s.get("composition"))) or "(none)"


def concept_text(screens: list[dict], depth: str, marked: bool = False) -> str:
    return (f"Read {where(screens)}, and the source in this worktree. Depth `{depth}`: {DEPTHS[depth]}.\n\n"
            "First, for each screen, its purpose: one line of who comes to it and what for. Then `hold`: what the "
            "depth holds, with its values — at `polish` the look (the palette, the type scale, the components), at "
            "`recompose` the palette's colours, at `fresh` nothing (leave it empty).\n\n"
            + (f"Then {CONCEPTS} concepts for these screens, changed together, each inside the held look and the "
               "current composition: a different way to answer the findings — what is fixed first and how far it "
               "goes. If the composition itself is wrong, say so in each concept's line; this depth does not "
               "rebuild it, a deeper run does. " if depth == "polish" else
               f"Then {CONCEPTS} composition concepts for these screens, changed together. Each is a different "
               "answer to the purpose: what the screen leads with, how it is grouped and cut, what folds away "
               "behind a tap — never two colourings or spacings of the same layout. Each changes hierarchy, layout, "
               "type, density and grouping together, within the hold. ")
            + "Each states its PC layout and its phone layout on their own, by the PC and phone guides in your "
            "instructions, never one scaled down to the other.\n\n"
            "Find each concept's references on the web: search for real products' screens that serve the same "
            "purpose well and open them. Name one or two original pages per concept, by an address that shows the "
            "screen without signing in (the server opens it and shoots it at PC and phone width), and what the "
            "concept takes from each: its structure, never its brand or text.\n\n"
            "The critic's verdict on each screen's composition:\n\n" + verdicts(screens)
            + "\n\nThe diagnosis's findings:\n\n" + numbered(screens)
            + ("\n\nWhat a person can do on these screens, by number:\n\n" + actions_listed(screens)
               + "\n\nMark each by the purpose, for every candidate alike: `keep` stays on the page, `hide` may fold "
               "behind a tap, `drop` may go"
               + (" — at `polish` keep what the screen offers now unless it plainly serves no one. "
                  if depth == "polish" else " — what the purpose needs is `keep`, what few use is `hide` or `drop`. ")
               if marked else "")
            + '\n\nEnd with a fenced block labelled `ui-concepts`: {"purposes": [{"screen": "<name>", "purpose": '
            '"..."}, one per screen], "hold": "...", "label": "...", "concepts": [{"name": "a short name", "label": '
            '"...", "line": "the idea in one or two sentences", "pc": "the PC layout", "phone": "the phone layout", '
            '"references": [{"url": "https://...", "take": "..."}]}, ' + f"exactly {CONCEPTS}]"
            + (', "marks": {"<number>": "keep | hide | drop", one per action}}. ' if marked else "}. ")
            + ui_improve.LABELLED + "\n")


def took(item: dict) -> str:
    """What a candidate built: its concept's name, or the axis or move a candidate from before took."""

    return (item.get("concept") or {}).get("name") or item["preset"]


def aim(item: dict, attached: bool = False) -> str:
    """What a candidate builds: its concept, or the one axis or move a candidate from before took. `attached`: the
    turn carries the reference pictures, as only the first build's does."""

    if c := item.get("concept"):
        return (f"Concept \"{c['name']}\": {c['line']}\nPC layout: {c['pc']}\nPhone layout: {c['phone']}\n"
                + ("References, attached as pictures where the page could be shot: " if attached else "References: ")
                + "; ".join(f"{r['url']} — {r['take']}" for r in c["references"]))
    if item["preset"] == "mix":   # two candidates mixed into one (`ui_hand.mix`): what to take, written there
        return item["brief"]
    if item["preset"] == "concept":   # asked for with `[다른 구성 하나 더]`: the builder finds it
        return "A concept of your own, different from every earlier candidate; name it in the summary."
    return f"Axis `{item['preset']}`: {PRESETS[item['preset']]}. " + (item.get("brief") or "")


def held(kept: dict) -> str:
    must = {kind: sorted({k for k, _ in kept.get(kind, [])}) for kind in ui_improve.KINDS}
    return ("These stay on the page, each with its value or text (their wording may change):\n\n"
            + "\n".join(f"- {label}: {', '.join(must[kind]) or '(none)'}" for kind, label in ui_improve.KINDS.items()))


def held_each(kept: dict, run: dict, screens: list[dict]) -> str:
    """What a builder is held to: the screens' actions with their marks, or in a run from before the marks, `held`
    for each picked screen, by name: `{screen: its kept record}`."""

    if "marks" in run["candidates"]:
        return ui_actions.marked_text(screens, run["candidates"]["marks"])
    if len(kept) == 1:
        return held(next(iter(kept.values())))
    return "\n\n".join(f"On `{name}`: " + held(record) for name, record in kept.items())


BLOCK = ('End with a fenced block labelled `ui-candidate`: {"answers": [the numbers of the findings this candidate '
         'addresses], "label": "...", "summary": "what changed and why, two or three sentences, naming any file '
         'split, changed props or moved state"}. ' + ui_improve.LABELLED + '\n')


def build_text(run: dict, screens: list[dict], item: dict, kept: dict, earlier: list[dict] = ()) -> str:
    c = run["candidates"]
    depth = depth_of(c["depth"])
    return (f"Build candidate {item['id']} for {where(screens)}.\n\n"
            f"What it keeps: {c['identity']}\n\nDepth `{depth}`: {DEPTHS[depth]}.\n\n" + aim(item, True) + "\n\n"
            + ("Earlier candidates, attached last, after the screens as they are now and the references: "
               + "; ".join(f"candidate {e['id']} ({took(e)}): "
                           f"{e.get('summary', '')}" for e in earlier)
               + (".\n\n" if item["preset"] == "mix" else
                  ". This one must answer the findings differently, inside the same held look and composition.\n\n"
                  if depth == "polish" else ". This one must arrive at a different composition: a different lead, "
                  "grouping and cut, not the same layout restyled.\n\n") if earlier else "")
            + "The critic's verdict on each screen's composition:\n\n" + verdicts(screens)
            + "\n\nThe diagnosis's findings, numbered:\n\n" + numbered(screens)
            + "\n\n" + held_each(kept, run, screens) + "\n\nEdit the source in this worktree. " + BLOCK)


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
            f"What it keeps: {c['identity']}\n\n{aim(item)}\n\nIts last summary: {item.get('summary', '')}\n\n"
            "The person's request:\n\n" + (request["text"] or "(only the pins)")
            + ("\n\nTheir pins, numbered as drawn on the attached pictures:\n\n" + pins if pins else "")
            + ui_refine.targeted(request) + ui_refine.taken(request)
            + "\n\nThe diagnosis's findings, numbered:\n\n" + numbered(screens)
            + "\n\n" + held_each(kept, run, screens) + "\n\nChange the source in this worktree to do what they asked. "
            + BLOCK)


def rebuild_text(run: dict, screens: list[dict], item: dict, kept: dict, diff: str) -> str:
    """A candidate whose files changed on the base branch, which did not move onto the latest commit as it was."""

    asked = [r["request"]["text"] for r in item.get("rounds", []) if r.get("request") and r["request"]["text"]]
    return (f"Rebuild candidate {item['id']} of {where(screens)} on the latest code in this worktree. It was made on "
            "an older commit as the change below; the files it touched have changed since, so it does not apply as "
            "it is. Make the same change on this code, keeping what the latest code changed.\n\n"
            f"What it keeps: {run['candidates']['identity']}\n\n{aim(item)}\n\n"
            f"Its last summary: {item.get('summary', '')}\n\n"
            + ("The person's requests it went through:\n\n" + "\n".join(f"- {a}" for a in asked) + "\n\n"
               if asked else "")
            + f"The change on the older commit:\n\n```diff\n{diff}\n```\n\n" + held_each(kept, run, screens) + "\n\n"
            + BLOCK)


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


def referenced(w: ui_improve.Worker, concepts: list[dict], folder: Path) -> list[dict]:
    """Each concept's reference pages, opened and shot one screenful at PC and phone width into `folder`; a page that
    refuses or times out keeps its fault instead of its pictures, and the run goes on."""

    import os

    from playwright.sync_api import sync_playwright

    folder.mkdir(parents=True, exist_ok=True)
    proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")   # the download cap's, when it runs
    out = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, **({"proxy": {"server": proxy}} if proxy else {}))
        try:
            for n, concept in enumerate(concepts, 1):
                refs = []
                for k, ref in enumerate(concept["references"], 1):
                    shots, faults = {}, []
                    for width, (x, y) in SIZES.items():
                        if w.halt.is_set():   # a stop or a restart: no further outside page is opened
                            raise refactor.Stop("cancelled")
                        w.phase = f"reference {ref['url']} {width}"
                        page = browser.new_page(viewport={"width": x, "height": y}, is_mobile=x < 768)
                        try:
                            page.goto(ref["url"], wait_until="load", timeout=30_000)
                            page.wait_for_timeout(1500)   # a page that paints after load
                            page.screenshot(path=str(folder / f"{n}-{k}-{width}.png"))
                            shots[width] = str(folder / f"{n}-{k}-{width}.png")
                        except Exception as exc:   # an outside site: its failure is the reason shown, never a stop
                            faults.append(f"{width}px — {type(exc).__name__}: "
                                          f"{(str(exc).splitlines() or [''])[0][:200]}")
                        finally:
                            page.close()
                    refs.append({**ref, "shots": shots, **({"fault": " · ".join(faults)} if faults else {})})
                out.append({**concept, "references": refs})
        finally:
            browser.close()
    return out


def identified(w: ui_improve.Worker, run: dict) -> dict:
    """The purposes, the hold and two concepts with their references shot; the person confirms them (`confirmed`)."""

    screens, c = screens_of(run), run["candidates"]
    depth = depth_of(c["depth"])
    kept = json.loads((ui_improve.folder_of(w.repo.name, w.rid) / "kept.json").read_text(encoding="utf-8"))
    marked = ui_actions.marked(screens, kept)   # a run diagnosed before the actions has none to mark
    actions = ui_actions.everyone(screens) if marked else None
    value = ui_improve.asked(w, run, "identity", concept_text(screens, depth, marked), "ui-concepts",
                             lambda v: concept_shape(v, [s["name"] for s in screens], actions),
                             seen(screens), tools=SEARCH)
    ui_improve.removed(w.repo, w.rid)
    concepts = referenced(w, value["concepts"], ui_improve.folder_of(w.repo.name, w.rid) / "references")
    if w.halt.is_set():   # a stop during the last page: the run stops rather than waiting at the question
        raise refactor.Stop("cancelled")
    identity = identity_of(value["purposes"], value["hold"])
    return w.note(candidates={**c, "depth": depth, "identity": identity, "label": value["label"], "items": [],
                              "purposes": value["purposes"], "hold": value["hold"], "concepts": concepts,
                              **({"marks": value["marks"]} if marked else {})},
                  phase="presets", state="waiting")


def identity_of(purposes: list[dict], hold: str) -> str:   # what every builder keeps
    return " ".join(f"`{p['screen']}`: {p['purpose']}" for p in purposes) + (f" Held: {hold}" if hold else "")


def before(run: dict, item: dict) -> list[dict]:
    """The candidates built before `item` and kept: its builder sees them, to arrive somewhere else."""

    return [i for i in run["candidates"]["items"] if i["id"] < item["id"] and i["state"] == "done"]


def shown(screens: list[dict], item: dict, earlier: list[dict]) -> tuple[Path, ...]:
    """A build's pictures: the screens as they are now, the concept's reference pages, then the earlier candidates,
    at most `ui_improve.MAX_IMAGES`."""

    refs = [Path(p) for r in (item.get("concept") or {}).get("references", []) for p in r.get("shots", {}).values()]
    them = [Path(v["shots"][str(width)]) for e in earlier for v in views(e, screens).values() for width in ui_improve.SEEN]
    return (*seen(screens), *refs, *them)[:ui_improve.MAX_IMAGES]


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
    refactor.git(path, "commit", "-q", "-m", f"ui-improve candidate {item['id']}: {took(item)}"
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
               answers=back["answers"], folded=back.get("folded") or [])   # the openers its tree has


def moved(w: ui_improve.Worker, run: dict, item: dict, path: Path) -> tuple[dict, dict]:
    """A candidate's commits since its old base, picked onto the run's new base; on a conflict, the builder
    rebuilds the change (`rebuild_text`)."""

    old = item["old"]
    if specs.sh(["git", "cherry-pick", f"{old['base']}..{old['commit']}"], path, 300).returncode:
        specs.sh(["git", "cherry-pick", "--abort"], path, 60)
        return put(w, run, item, state="revise")
    return put(w, run, item, state="built", commit=refactor.git(path, "rev-parse", "HEAD"),
               branch=branch_of(w.rid, item))


def missing(path: Path, c: dict, screens: list[dict], kept: dict, item: dict, shot: dict) -> list[str]:
    """What a built candidate lost, at any width: by the marked actions (`ui_actions.missed`), or in a run from
    before the marks, any element of the kept record."""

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
                images = tuple(map(Path, [*(item["request"].get("drawn") or (
                    v["shots"][str(s)] for v in views(item, screens).values() for s in ui_improve.SEEN)),
                    *(item["request"].get("take") or {}).get("shots", [])]))   # the other candidate's, last
            else:
                task, images = build_text(run, screens, item, at, earlier := before(run, item)), shown(
                    screens, item, earlier)
            value = ui_improve.asked(w, run, f"build {item['id']}",
                                     task + (repair_text(item) if item["state"] == "repair" else ""),
                                     "ui-candidate", lambda v: candidate_shape(v, count, c.get("marks")), images,
                                     where=path,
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
                ids = {a["id"] for a in ui_actions.of(s)}   # each screen clicks only the openers of its own actions
                openers = list(dict.fromkeys(f["opener"] for f in item.get("folded") or () if f["action"] in ids))
                reach = ui_actions.reacher(openers, ui_improve.KEPT, ui_improve.settled) if openers else None
                shot[s["name"]] = take(s, lambda width, sub=sub: sub / f"{width}.png", reach)
        gone = missing(path, c, screens, kept, item, shot)
        if gone:
            run, item = put(w, run, item, state="repair", repairs=item["repairs"] + 1,
                            problems=[f"지켜야 할 것을 잃었다: {p}" for p in gone])
            continue
        changes = refactor.git(path, "diff", "--name-status", "--find-renames", run["base"], "HEAD").splitlines()
        each = {name: {"shots": shots, "findings": found,
                       "kept": ui_improve.counts(record[str(ui_improve.KEPT_AT)])}
                for name, (shots, found, record) in shot.items()}
        for name, fate in ui_refine.fated(screens, c, item.get("folded") or [], kept, shot).items():
            each[name]["fates"] = fate
        top = each[screens[0]["name"]]   # the first screen's, at the top, where a card from before reads them
        done = {"shots": top["shots"], "findings": top["findings"], "views": each,
                "files": [line.split("\t")[-1] for line in changes],
                "structural": [line.replace("\t", " ") for line in changes if line[:1] in "ADR"]}
        # Each round is a checkpoint: its commit, its shots and what it was asked, kept for the card.
        rounds = [*item.get("rounds", []), {"n": len(item.get("rounds", [])), "commit": item["commit"],
                                            "summary": item["summary"], "label": item.get("label", ""),
                                            "answers": item["answers"], "folded": item.get("folded") or [],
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
    depth: str = "recompose"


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
    targets: list[ui_refine.Target] = []   # elements right-clicked on the after picture or the live frame
    take: ui_refine.Take | None = None   # one part of another candidate, brought into this one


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
    names, depth = body.screens or [body.screen], depth_of(body.depth)
    with ui_improve._files:
        run = ready(repo, rid)
        if run.get("candidates"):
            raise HTTPException(409, "이 진단에는 이미 후보가 있다")
        if not names or len(set(names)) != len(names) or not set(names) <= {s["name"] for s in run["screens"]} \
                or depth not in DEPTHS:
            raise HTTPException(400, "진단한 화면 하나 이상과 polish·recompose·fresh 가운데 하나를 골라라")
        run = ui_improve.update(repo.name, rid, state="stopped", phase="identity", stopped=None,
                                candidates={"screens": names, "depth": depth, "identity": "", "items": []})
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)


class Depth(BaseModel):
    depth: str


@ui_improve.router.put("/api/ui/runs/{rid}/candidates/depth")
def deepened(rid: str, body: Depth) -> dict:
    """The depth, picked after the diagnosis with the critic's verdicts in view; the concept turn comes next."""

    repo, depth = current_repo(), depth_of(body.depth)
    if depth not in DEPTHS:
        raise HTTPException(400, "polish·recompose·fresh 가운데 하나를 골라라")
    with ui_improve._files:
        run = ui_improve.mine(repo, rid)
        if run["state"] != "waiting" or run["phase"] != "depth":
            raise HTTPException(409, "깊이를 고를 단계가 아니다")
        run = ui_improve.update(repo.name, rid, state="stopped", phase="identity", stopped=None,
                                candidates={**run["candidates"], "depth": depth})
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)


class Marks(BaseModel):
    marks: dict[str, str] | None = None


@ui_improve.router.post("/api/ui/runs/{rid}/candidates/concepts")
def confirmed(rid: str, body: Marks | None = None) -> dict:
    """The person confirms the purposes, the concepts and the actions' marks, changed where they chose: a
    candidate each concept, built in turn."""

    repo = current_repo()
    with ui_improve._files:
        run = ui_improve.mine(repo, rid)
        c = run.get("candidates") or {}
        if run["state"] != "waiting" or run["phase"] != "presets" or not c.get("concepts"):
            raise HTTPException(409, "후보 방향을 확인할 단계가 아니다")
        if body is not None and body.marks is not None:
            try:
                c = {**c, "marks": ui_actions.marks_shape(body.marks, ui_actions.everyone(screens_of(run)))}
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        items = [{"id": n, "preset": "concept", "concept": concept, "brief": concept["line"], "aim": concept["label"],
                  "state": "queued", "repairs": 0} for n, concept in enumerate(c["concepts"], 1)]
        run = ui_improve.update(repo.name, rid, state="stopped", phase="build", stopped=None,
                                candidates={**c, "items": items})
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)


@ui_improve.router.post("/api/ui/runs/{rid}/candidates/more")
def more(rid: str) -> dict:
    """One more candidate, a composition its builder finds that differs from every earlier one."""

    repo = current_repo()
    with ui_improve._files:
        run = ready(repo, rid)
        c = run.get("candidates")
        if not c or not c["items"]:
            raise HTTPException(409, "먼저 후보를 만든다")
        item = {"id": len(c["items"]) + 1, "preset": "concept", "brief": "", "state": "queued", "repairs": 0}
        run = ui_improve.update(repo.name, rid, state="stopped", phase="build", stopped=None,   # back to comparing
                                candidates={**c, "focus": None, "items": [*c["items"], item]})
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
        if not body.text.strip() and not body.pins and not body.targets and not body.take:
            raise HTTPException(400, "요청 글을 적거나, 그림에 핀을 찍거나, 요소를 우클릭해라")
        if any(p.width not in ui_improve.WIDTHS or p.screen and p.screen not in ui_improve.picked(run)
               for p in body.pins):
            raise HTTPException(400, "핀은 찍은 폭의 그림 위에 있어야 한다")
        request = {"text": body.text.strip(), "pins": [{**p.model_dump(), "note": p.note.strip()} for p in body.pins],
                   "targets": ui_refine.targets_of(body.targets, run),
                   **({"take": ui_refine.take_of(body.take, repo, run, cid)} if body.take else {})}
        item = {**item, "state": "revise", "from": item["commit"], "request": request, "problems": []}
        run = ui_improve.update(repo.name, rid, state="stopped", phase="build", stopped=None, candidates={
            **c, "items": [item if i["id"] == cid else i for i in c["items"]]})
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)
