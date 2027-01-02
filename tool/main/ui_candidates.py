"""Concept selection, HTML candidates and compatibility with earlier commit-based runs."""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path

from fastapi import HTTPException
from typing import Literal

from pydantic import BaseModel, Field

from common import worktree_home

from . import oneshot_ui_text, refactor, specs, ui_actions, ui_consistency, ui_improve, ui_references, ui_refine
from . import ui_preview
from .query import ROOT, current_repo
from .ui_concepts import ART_FIELDS, CONCEPTS, DEEP_FIELDS, concept_limits, concept_shape
from .ui_verification import checked, local_repair, missing as missing, repair_text
from .ui_mockups import LEGACY_BUILDER, bare_checkout as bare_checkout, mockup_blocks as mockup_blocks, shoot_mockups as shoot_mockups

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
MAX_LAUNCH_REPAIRS = 3
MAX_KEPT_REPAIRS = 8
MAX_STALLED_REPAIRS = 2
TESTS = re.compile(r"(^|/)(tests?|__tests__|e2e|specs?)/|\.(test|spec)\.[^/]+$")
BUILDER = (ROOT / "tool/prompts/ui-builder.md").read_text(encoding="utf-8") + "\n\n" + ui_improve.GUIDES


def depth_of(name: str) -> str:
    return OLD.get(name, name)


def candidate_shape(value, count: int, marks: dict | None = None) -> dict:
    """The builder's block; with the run's `marks`, also the `hide` actions it folded (`folded`)."""

    if not isinstance(value, dict):
        raise ValueError("`ui-candidate` 는 객체다")
    validation = ui_improve.Validation()
    if not isinstance(value.get("summary"), str) or not value["summary"].strip():
        validation.errors.append("`summary` 가 있어야 한다")
    answers = value.get("answers", [])
    if not isinstance(answers, list):
        validation.errors.append("`answers` 는 발견 번호 목록이다")
    else:
        for i, n in enumerate(answers, 1):
            if count == 0:
                validation.errors.append(f"`answers[{i}]` 는 발견이 없으므로 `answers` 를 `[]` 로 비워야 한다")
            elif type(n) is not int or not 1 <= n <= count:
                validation.errors.append(f"`answers[{i}]` 는 1..{count} 의 발견 번호여야 한다")
    label = validation.check(ui_improve._text, value.get("label"), "label", ui_improve.LABEL)
    extra = {} if marks is None else {"folded": validation.check(ui_actions.folded_shape, value.get("folded"), marks)}
    if "direction" in value:
        extra["direction"] = validation.check(ui_improve._text, value["direction"], "direction", 800)
    validation.finish()
    return {"summary": value["summary"].strip()[:1200], "answers": sorted(set(answers)), "label": label, **extra}


# -- The texts -----------------------------------------------------------------

def screens_of(run: dict, item: dict | None = None) -> list[dict]:
    """The screens picked to improve, as shot, in the order picked: every candidate changes them all."""

    screens = ui_improve.picked_screens(run)
    if moves := (item or {}).get("action_destinations"):
        assigned = {s["name"]: [] for s in screens}
        for s in screens:
            name = s["name"]
            for action in ui_actions.of(s):
                dest = moves.get(str(action["id"]))
                if dest in assigned and dest != name:
                    assigned[dest].append(dict(action, moved_from=name))
                else:
                    assigned[name].append(action)
        return [dict(s, composition=dict(s.get("composition") or {}, actions=assigned[s["name"]])) for s in screens]
    return screens


def views(item: dict, screens: list[dict]) -> dict:
    """A built candidate's `{screen: {shots, findings, kept}}`; one from before several screens holds its single
    screen's at the top."""

    return item.get("views") or {screens[0]["name"]: {"shots": item["shots"], "findings": item.get("findings", []),
                                                      "kept": item.get("kept", {})}}


def seen(screens: list[dict]) -> tuple[Path, ...]:
    images = tuple(Path(s["shots"][str(width)]) for s in screens
                   for width in (ui_improve.SEEN[:1] if s.get("size") else ui_improve.SEEN)
                   if str(width) in (s.get("shots") or {}))
    if len(images) > ui_improve.MAX_IMAGES:
        return tuple(Path(s["shots"][str(ui_improve.SEEN[0])]) for s in screens
                     if str(ui_improve.SEEN[0]) in (s.get("shots") or {}))
    return images


def numbered(screens: list[dict], targets: list[dict] | None = None) -> str:
    """Every picked screen's findings, numbered as one list: a candidate answers them by these numbers."""

    many = len(screens if targets is None else targets) > 1
    return "\n".join(f"{n}. " + (f"[{s['name']}] " if many else "") + f"[{f['tier']}] {f['what']}"
                     + (f" — fix: {f['fix']}" if f.get("fix") else "")
                     for n, (s, f) in enumerate(((s, f) for s in screens for f in s["findings"]), 1)
                     if targets is None or s in targets) or "(none)"


def actions_listed(screens: list[dict]) -> str:
    lines = []
    for screen in screens:
        if actions := ui_actions.of(screen):
            lines.append(f"[{screen['name']}]")
            lines.extend(f"{a['id']}. {a['do']} — " + ", ".join(a.get("keys", [])) for a in actions)
    return "\n".join(lines) or "(none)"


def where(screens: list[dict], *, selected: bool = False) -> str:
    names = ", ".join(f"`{s['name']}` at `{s['path']}`" for s in screens)
    if selected:
        return f"the screen {names}" if len(screens) == 1 else f"the screens {names}, changed together"
    if any(s.get("size") for s in screens) or len(screens) * len(ui_improve.SEEN) > ui_improve.MAX_IMAGES:
        single = sum(1 if s.get("size") else len(ui_improve.SEEN) for s in screens) > ui_improve.MAX_IMAGES
        return f"the screens {names}, attached in order " + (
            "at desktop or fixed window size" if single else "at desktop and phone widths or once per fixed window")
    return ((f"the screen {names}, attached as it is now at " if len(screens) == 1 else
             f"the screens {names}, changed together, each attached as it is now at ")
            + " and ".join(f"{w}px" for w in ui_improve.SEEN))


def counted(screens: list[dict]) -> int:
    return sum(len(s["findings"]) for s in screens)


def verdicts(screens: list[dict]) -> str:
    return "\n".join(f"- `{s['name']}`: composition " + ("wrong" if c["wrong"] else "sound") + f" — {c['why']}"
                     for s in screens if (c := s.get("composition"))) or "(none)"


def theme_contract(screens, depth):
    themes = [f"`{s['name']}` ({s['theme']})" for s in screens if s.get("theme") in ("dark", "light")]
    if depth == "fresh" or not themes:
        return ""
    return ("Match the captured app's default rendered theme for " + ", ".join(themes)
            + ". Switch alternate themes via an explicit class or attribute (html.light / html.dark or data-theme) "
            "instead of @media (prefers-color-scheme) so headless captures keep the default.\n\n")


def _concept_context(screens, preview):
    if preview:
        # Detailed fixes go to the builder. Direct runs never show the manual mark explanations.
        findings = "\n".join(f"[{s['name']}] " + " · ".join(dict.fromkeys(
            f.get("label") or f.get("rule") or f["what"] for f in s["findings"])) for s in screens if s["findings"]) or "(none)"
        source = (f"Plan {where(screens, selected=True)}. Use the supplied diagnosis and action inventory.\n"
                  f"Representative captures only: {where(preview)}. "
                  "Describe the overall direction and these representative layouts once. The other screens and "
                  "their states inherit them. Still provide one purpose for every screen and account for every action. "
                  "Preserve every distinct function. Consolidate redundant shortcuts to the same action. "
                  "Define an art direction, not fixed coordinates. The builder should size the main visual to the "
                  "task at each viewport. Never demote the only useful action to a peripheral tab. ")
        marks = ', "marks": {"<number>": "keep | hide", one per action}}. Omit explanations for marks. '
    else:
        findings = numbered(screens)
        source = f"Read {where(screens)}, and the source in this worktree. "
        marks = (', "marks": {"<number>": "keep | hide | drop", one per action}, '
                 '"mark_reasons": {"<number>": "brief reason"}}. Reasons are optional, only for hide or drop, '
                 'at most 100 characters each. ')
    return findings, source, marks


def concept_text(screens: list[dict], depth: str, marked: bool = False, *, preview=None) -> str:
    limits = ", ".join(f"`{key}` {limit}" for key, limit in concept_limits(len(preview or screens)).items()
                       if depth != "polish" or key not in DEEP_FIELDS and key not in ART_FIELDS)
    findings, source, marks = _concept_context(screens, preview)
    axes = "" if depth == "polish" else (
        "1. Craft-Native Evolution: perfect the native interaction with clear spatial hierarchy, controlled "
        "density and less noise. 2. Cross-Domain Structural Transfer: find an unrelated field solving the same "
        "cognitive task. Borrow its spatial grammar, rhythm and hierarchy. Consider field guides, precision "
        "instruments, maps or archives as starting points only. Use distinct analogy_domain values. "
        "Give BOTH concepts a specific visual signature worth choosing: art direction, expressive type, "
        "palette, icon construction and a distinctive content treatment. Explain how it scales down to a "
        "phone and survives in secondary states. A familiar interaction deserves as much finish as a bold one.\n\n"
        + oneshot_ui_text.ART_BRIEF)
    return (source + f"Depth `{depth}`: {DEPTHS[depth]}.\n\n"
            + theme_contract(screens, depth)
            + "First, for each screen, its purpose: one line of who comes to it and what for. Then `hold`: what the "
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
            + "Describe the first visit and the core workflow separately. Specify the single visible action "
            "that starts each task, what changes when pressed, and the visual detail that carries the composition "
            "even when records are sparse or their media repeat. Keep the strongest details from the original. "
            "Each states its PC layout and its phone layout on their own, by the PC and phone guides in your "
            "instructions, never one scaled down to the other.\n\n"
            "Before choosing concepts, infer the interaction archetype (such as dense triage or progressive "
            "comparison). Consider interaction mechanism, layout grammar, typography and visual craft.\n\n" + axes +
            "Anti-cliché: reject the default reflex (code host, chat bubbles, generic document template) unless "
            "a specific mechanism beats the cross-domain alternative.\n\n"
            + ("Work from first principles. Do not browse. Return empty references arrays.\n\n" if preview else
            "Look for excellent public product tours, feature showcases, interactive demos, design systems, "
            "component showcases, curated galleries, full-screen case studies, apps or publications. Check "
            "access and composition with WebFetch. Exclude login and consent walls, empty inputs, simple "
            "playgrounds and dated bare API docs. The server captures PC and phone screenshots for visual review. "
            "Describe the structure to borrow, never branding or text. References: 0 to 2 items (empty [] allowed "
            'when principle-driven). Return "references": [] unless both craft and structural fit are strong.\n\n')
            + "The critic's verdict on each screen's composition:\n\n" + verdicts(screens)
            + "\n\nThe diagnosis's findings:\n\n" + findings
            + ("\n\nWhat a person can do on these screens, by number:\n\n" + actions_listed(screens)
               + "\n\nCompare keys across states. Reuse one entry point per intent and target. Distinguish "
               "different objects and recovery paths. Mark each for every candidate alike: `keep` stays on the page, "
               "`hide` may fold behind a tap. "
               + ("Choose only keep or hide. Allow blocked actions to fold when a useful alternative exists. "
                  "Keep every function reachable. " if preview else
                  "`drop` may go — at `polish` keep what the screen offers now unless it plainly serves no one. "
                  if depth == "polish" else "Use `keep` for what the purpose needs and `hide` or `drop` for what few use. ")
               if marked else "")
            + '\n\nEnd with a fenced block labelled `ui-concepts`: {"purposes": [{"screen": "<name>", "purpose": '
            '"..."}, one per screen], "hold": "...", "label": "...", "concepts": [{"name": "a short name", "label": '
            '"...", "line": "the idea in one or two sentences", "pc": "the PC layout", "phone": "the phone layout", '
            + ("" if depth == "polish" else '"interaction_archetype": "...", "analogy_domain": "...", '
               '"structural_transfer": "...", ' + oneshot_ui_text.ART_EXAMPLE)
            + ('"references": []}, ' if preview else '"references": [{"url": "https://...", "take": "..."}]}, ')
            + f"exactly {CONCEPTS}]" + (marks if marked else "}. ")
            + ui_improve.LABELLED + f"\nMaximum characters per string, including spaces: {limits}. "
            "These are totals across all selected screens for each layout and hold. State shared rules once, "
            "then only the differences. Keep well below the limits. Check both concepts before returning.\n")


def took(item: dict) -> str:
    """What a candidate built: its concept's name, or the axis or move a candidate from before took."""

    return (item.get("concept") or {}).get("name") or item["preset"]


def aim(item: dict, attached: bool = False, *, locked_only: bool = False) -> str:
    """What a candidate builds: its concept, or the one axis or move a candidate from before took. `attached`: the
    turn carries the reference pictures, as only the first build's does."""

    direction = (item.get("studio") or {}).get("direction")
    locked = f"Locked visual direction: {direction}\n" if direction else ""
    c = item.get("concept") or {}
    art = "".join(f"{key.replace('_', ' ').capitalize()}: {c[key]}\n" for key in ART_FIELDS if c.get(key))
    if locked and (locked_only or item.get("mockups") and item.get("state") == "revise"):
        return locked + art
    if c:
        idea = (f"{locked}Concept \"{c['name']}\": {c['line']}\nPC layout: {c['pc']}\nPhone layout: {c['phone']}\n"
                + "".join(f"{key.replace('_', ' ').capitalize()}: {c[key]}\n"
                          for key in DEEP_FIELDS if c.get(key)) + art)
        refs = c.get("references") or []
        if not refs:
            return idea + ("References: none — compose from first principles using the concept's interaction "
                           "archetype, analogy domain, and structural transfer without external template constraints.")
        return (idea + ("References, attached as pictures where the page could be shot: " if attached else "References: ")
                + "; ".join(f"{r['url']} — {r['take']}" for r in refs))
    if item["preset"] in ("mix", "compose"):
        return item["brief"] + (item.get("diffs", "") if attached else "")   # the changes, for its first build only
    if item["preset"] == "concept":   # asked for with `[다른 구성 하나 더]`: the builder finds it
        if locked:
            return locked
        if item.get("mockups"):
            return "Retain the existing candidate's visual direction. " + item.get("summary", "")
        return ("A concept of your own, different from every earlier candidate; name it in the summary. "
                "Explore a new spatial metaphor and structural principle from an unrelated domain.")
    return f"Axis `{item['preset']}`: {PRESETS[item['preset']]}. " + (item.get("brief") or "")


def held(kept: dict) -> str:
    must = {kind: sorted({k for k, _ in kept.get(kind, [])}) for kind in ui_improve.KINDS}
    return ("These stay on the page, each with its value or text (their wording may change):\n\n"
            + "\n".join(f"- {label}: {', '.join(must[kind]) or '(none)'}" for kind, label in ui_improve.KINDS.items()))


def held_each(kept: dict, run: dict, screens: list[dict], *, adoption: bool = False) -> str:
    """Render the action contract for a builder or for adoption, falling back to kept records for older runs."""

    roles = "".join(f"[{s['name']}] {ui_consistency.surface_rule(s)}\n" for s in screens
                    if s.get("surface") or s.get("state_of"))
    if "marks" in run["candidates"]:
        render = ui_actions.adopted_contract_text if adoption else ui_actions.marked_text
        return roles + render(screens, run["candidates"]["marks"])
    if len(kept) == 1:
        return roles + held(next(iter(kept.values())))
    return roles + "\n\n".join(f"On `{name}`: " + held(record) for name, record in kept.items())


BLOCK = ('End with a fenced block labelled `ui-candidate`: {"answers": [the numbers of the findings this candidate '
         'addresses], "label": "...", "summary": "what changed and why, two or three sentences, naming any file '
         'split, changed props or moved state"}. ' + ui_improve.LABELLED + '\n')


def build_text(run: dict, screens: list[dict], item: dict, kept: dict, earlier: list[dict] = ()) -> str:
    c = run["candidates"]
    depth = depth_of(c["depth"])
    manifest = ui_references.attachment_manifest(screens, item, earlier)
    return (f"Build candidate {item['id']} for {where(screens, selected=bool(manifest))}.\n\n"
            + theme_contract(screens, depth)
            + f"What it keeps: {c['identity']}\n\nDepth `{depth}`: {DEPTHS[depth]}.\n\n" + aim(item, True) + "\n\n"
            + manifest
            + ("Earlier candidates (available images come last): "
               + "; ".join(f"candidate {e['id']} ({took(e)}): "
                           f"{e.get('summary', '')}" for e in earlier)
               + (".\n\n" if item["preset"] == "mix" else
                  ". This one must answer the findings differently, inside the same held look and composition.\n\n"
                  if depth == "polish" else ". This one must arrive at a different composition: a different lead, "
                  "grouping and cut, not the same layout restyled.\n\n") if earlier else "")
            + "The critic's verdict on each screen's composition:\n\n" + verdicts(screens)
            + "\n\nThe diagnosis's findings, numbered:\n\n" + numbered(screens)
            + "\n\n" + held_each(kept, run, screens) + "\n\nReturn standalone HTML mockups; do not edit source. " + BLOCK)


def _pin_text(pins):
    return "\n".join(f"{n}. on the {p['side']} picture" + (f" of `{p['screen']}`" if p.get("screen") else "")
                    + f" at {p['width']}px, {round(p['x'] * 100)}% across and "
                    f"{round(p['y'] * 100)}% down: {p['note'] or '(no note; see the request)'}"
                    for n, p in enumerate(pins, 1))


def revise_text(run: dict, screens: list[dict], item: dict, kept: dict) -> str:
    """A person's request on a finished candidate: their text, and each pin with its note; the pictures with the
    numbered pins drawn on them travel with the turn."""

    request, c = item["request"], run["candidates"]
    pins = _pin_text(request["pins"])
    intro = f"Revise candidate {item['id']} of {where(screens, selected=True)}. "
    identity = c["identity"]
    if item.get("mockups"):
        names = {s["name"] for s in screens}
        purposes = [p for p in c.get("purposes", []) if p["screen"] in names]
        if len(purposes) == len(names) and "hold" in c:
            identity = identity_of(purposes, c["hold"])
    else:
        intro += "This worktree holds the current candidate. Before pictures show the original app. "
    oneshot_extra = ""
    if meta := run.get("oneshot"):
        oneshot_extra = "\n\n" + "\n\n".join(oneshot_ui_text.studio_context(meta, s) for s in screens)
    text = (intro +
            f"What it keeps: {identity}\n\n{aim(item)}\n\nIts last summary: {item.get('summary', '')}\n\n"
            "The person's request:\n\n" + (request["text"] or ("(only the part below)" if request.get("take")
                                                              else "(use the selections and notes below)"))
            + ("\n\nTheir pins, numbered as drawn on the attached pictures:\n\n" + pins if pins else "")
            + ui_refine.targeted(request) + ui_refine.taken(request)
            + ('\nNo numbered findings supplied. Return "answers": [].' if item.get("mockups") and (not request.get("take") or request["take"].get("element"))
               and not request.get("deep") else
               "\n\nThe diagnosis's findings, numbered:\n\n" + numbered(screens_of(run) if item.get("mockups") else screens))
            + oneshot_extra
            + "\n\n" + held_each(kept, run, screens) + "\n\nChange the source in this worktree to do what they asked. "
            + BLOCK)
    if item.get("mockups"):
        from .ui_mockups import revised

        return revised(text.replace("Change the source in this worktree", "Update the HTML mockup"), screens, item)
    return text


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


# -- The phases ----------------------------------------------------------------

def place(repo: Path, rid: str, item: dict) -> Path:
    return worktree_home(repo) / f"ui-cand-{rid}-{item['id']}"


def branch_of(rid: str, item: dict) -> str:
    return f"ui-improve/{rid}/{item['id']}-{item['preset']}"


def put(w: ui_improve.Worker, run: dict, item: dict, **fields) -> tuple[dict, dict]:
    with ui_improve._files:
        run = ui_improve.load(w.repo.name, w.rid) or run
        c = run["candidates"]
        item = {**item, **fields}
        run = w.note(candidates={**c, "items": [item if i["id"] == item["id"] else i for i in c["items"]]})
        return run, item


def referenced(w: ui_improve.Worker, concepts: list[dict], folder: Path) -> list[dict]:
    return ui_references.shoot_references(w, concepts, folder)


def _oneshot_concepts(w, run, meta, direct):
    limits = ", ".join(f"`{k}` {v}" for k, v in concept_limits(max(1, min(4, len(meta.get("features") or [])))).items())
    prompt = oneshot_ui_text.concept_text(meta, concepts=CONCEPTS, limits=limits, labelled=ui_improve.LABELLED,
                                          direct=direct)

    def shape_oneshot(v):
        parsed_screens = oneshot_ui_text.validate_screens(v, meta)
        purposes = v.get("purposes") or [{"screen": s["name"], "purpose": s["purpose"]} for s in parsed_screens]
        checked = concept_shape({**v, "purposes": purposes, "hold": v.get("hold", "")},
                                [s["name"] for s in parsed_screens], actions=None, depth="fresh")
        return {**checked, "screens": parsed_screens}

    value = ui_improve.asked(w, run, "identity", prompt, "ui-concepts", shape_oneshot, (),
                              tools="" if direct else "WebSearch,WebFetch", isolate=direct)
    screens, marks, reasons = oneshot_ui_text.build_screens_and_marks(value["screens"], meta)
    return value, screens, marks, reasons


def identified(w: ui_improve.Worker, run: dict) -> dict:
    """Plan both candidates. Direct runs build immediately, manual runs wait for the owner."""
    c = run["candidates"]
    direct = bool(c.get("direct"))
    depth = depth_of(c["depth"])
    if meta := run.get("oneshot"):
        value, screens, marks, reasons = _oneshot_concepts(w, run, meta, direct)
        hold = ""
    else:
        screens = screens_of(run)
        kept = json.loads((ui_improve.folder_of(w.repo.name, w.rid) / "kept.json").read_text(encoding="utf-8"))
        marked = ui_actions.marked(screens, kept)   # a run diagnosed before the actions has none to mark
        actions = ui_actions.everyone(screens) if marked else None
        preview = ui_preview.representatives(screens) if direct else None
        value = ui_improve.asked(w, run, "identity", concept_text(screens, depth, marked, preview=preview), "ui-concepts",
                                 lambda v: concept_shape(v, [s["name"] for s in screens], actions, depth=depth),
                                 seen(preview or screens), tools="" if direct else SEARCH, isolate=direct)
        marks = value["marks"] if marked else None
        if direct and marks:
            # Only the manual path lets the owner approve removing a distinct action.
            marks = {k: "hide" if v == "drop" else v for k, v in marks.items()}
        reasons = value.get("mark_reasons", {})
        hold = value["hold"]
    if direct:
        concepts = [dict(idea, references=[]) for idea in value["concepts"]]
    else:
        folder = ui_improve.folder_of(w.repo.name, w.rid) / "references"
        concepts = referenced(w, value["concepts"], folder)
        if w.halt.is_set():
            raise refactor.Stop("cancelled")
        concepts = ui_references.curate_references(w, run, screens, concepts, folder, depth, shoot=referenced)
    if w.halt.is_set():   # a stop during the last page: the run stops rather than waiting at the question
        raise refactor.Stop("cancelled")
    ui_improve.removed(w.repo, w.rid)
    group = {**c, "depth": depth, "identity": identity_of(value["purposes"], hold), "label": value["label"],
             "items": [], "purposes": value["purposes"], "hold": hold, "concepts": concepts}
    if marks is not None:
        group.update(marks=marks, ai_marks=dict(marks), mark_reasons=reasons)
    fields = {}
    if meta:
        group["screens"] = [s["name"] for s in screens]
        fields["screens"] = screens
    if group.pop("direct", False):
        return w.note(**fields, candidates=queued_concepts(group, True), phase="build")
    return w.note(**fields, candidates=group, phase="presets", state="waiting")


def identity_of(purposes: list[dict], hold: str) -> str:   # what every builder keeps
    return " ".join(f"`{p['screen']}`: {p['purpose']}" for p in purposes) + (f" Held: {hold}" if hold else "")


def before(run: dict, item: dict) -> list[dict]:
    """The candidates built before `item` and kept: its builder sees them, to arrive somewhere else."""

    return sorted((i for i in run["candidates"]["items"] if i["id"] < item["id"] and i["state"] == "done"),
                  key=lambda i: i["id"] not in item.get("mix", ()))   # a mix's two first, so the picture cap keeps them


def shown(screens: list[dict], item: dict, earlier: list[dict]) -> tuple[Path, ...]:
    return ui_references.allocate_images(screens, item, earlier)[0]


def checkout(w: ui_improve.Worker, run: dict, item: dict) -> Path:
    """The candidate's worktree on its own branch from the run's base commit, with the checkout's install."""

    path, branch = place(w.repo, w.rid, item), branch_of(w.rid, item)
    refactor.ensure_worktree(w.repo, path, run["base"], branch=branch, allow_detached=bool(item.get("variants")))
    ui_improve.installed(w.repo, path)
    return path


def drawn(w: ui_improve.Worker, screens: list[dict], item: dict, folder: Path) -> list[str]:
    """Each picture the person pinned, with its pins drawn on it as numbered dots, in `folder`. A pin names its
    screen; one from before several screens were picked is on the first."""

    from . import ui_browser

    first = screens[0]["name"]
    pins = [(n, {**p, "screen": p.get("screen") or first}) for n, p in enumerate(item["request"]["pins"], 1)]
    pictures = list(dict.fromkeys((p["screen"], p["side"], p["width"]) for _, p in pins))
    before, after = {s["name"]: s["shots"] for s in screens}, {k: v["shots"] for k, v in views(item, screens).items()}
    def capture(browser):
        out = []
        page = browser.new_page()
        try:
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
            page.close()
        return out
    return ui_browser.run(capture)


def committed(path: Path, item: dict) -> tuple[str, list[str]]:
    """What the turn left, committed on the candidate's branch: `(commit, test files put back)`; the commit is empty
    when nothing else changed."""

    refactor.git(path, "add", "-A", "--", ".", ":(exclude,glob)**/node_modules/**",
                 *(ui_improve.kept_out(p) for p in ui_improve.cargo_roots(path)))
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


def legacy_built(w: ui_improve.Worker, run: dict) -> dict:
    """Keep partial repairs resumable, and stop stalled or excessively long repair sequences."""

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
    launch_failures = 0
    kept_failures, stalled, previous = 0, 0, None
    while item["state"] != "done":
        problems, failed = [], {}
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
            focus = ([s for s in screens if s["name"] in item.get("repair_screens", [])]
                     if item["state"] == "repair" and item.get("commit") else [])
            if focus:
                task, images = local_repair(run, focus, item, at), seen(focus)
            elif item.get("old"):
                task, images = rebuild_text(run, screens, item, at, refactor.git(
                    path, "diff", item["old"]["base"], item["old"]["commit"])), seen(screens)
            elif item.get("request"):
                task = revise_text(run, screens, item, at)
                if item["request"]["pins"] and not item["request"].get("drawn"):
                    run, item = put(w, run, item, request={**item["request"], "drawn": drawn(w, screens, item, folder)})
                by_name = views(item, screens)
                current = [{**by_name[s["name"]], "size": s.get("size")} for s in screens if s["name"] in by_name]
                images, manifest = ui_refine.revision_images(item["request"], seen(current))
                task = manifest + task
            else:
                task, images = build_text(run, screens, item, at, earlier := before(run, item)), shown(
                    screens, item, earlier)
            task = task.replace("Return standalone HTML mockups; do not edit source.", "Edit the source in this worktree.")
            value = ui_improve.asked(w, run, f"build {item['id']}",
                                     task + (repair_text(item) if item["state"] == "repair" and not focus else ""),
                                     "ui-candidate", lambda v: candidate_shape(v, count, c.get("marks")), images,
                                     where=path,
                                     system=LEGACY_BUILDER, write=True, tools=TOOLS)
            if focus:
                ids = {a["id"] for s in focus for a in ui_actions.of(s)}
                if "marks" in c:
                    value["folded"] = [f for f in item.get("folded") or [] if f["action"] not in ids] + [
                        f for f in value["folded"] if f["action"] in ids]
                value["answers"] = sorted(set(item.get("answers", [])) | set(value["answers"]))
            commit, back = committed(path, item)
            head = refactor.git(path, "rev-parse", "HEAD")
            if head == item.get("from", run["base"]):
                problems = [
                    "화면 소스에 바뀐 것이 없다 — 요청대로 화면을 바꿔라"
                    + (f" (테스트 파일은 되돌렸다: {', '.join(back)})" if back else "")]
            else:
                run, item = put(w, run, item, state="built", commit=head, branch=branch_of(w.rid, item),
                                reverted=sorted({*item.get("reverted", []), *back}), **value)
        try:
            if not problems:
                focus = item.get("repair_screens") or []
                if set(focus) == {s["name"] for s in screens}:
                    focus = []
                shot, failed = checked(w, run, item, path, screens, kept, folder, focus)
                if focus and not failed:
                    # Preflight replayed state without the skipped pictures; a fresh seed owns the final record.
                    shot, failed = checked(w, run, item, path, screens, kept, folder)
        except refactor.Stop as exc:
            if w.halt.is_set():
                raise refactor.Stop("cancelled") from exc
            if exc.reason != "ready" and not (exc.reason == "app" and exc.kind in ("exited", "seed", "setup")):
                raise
            launch_failures += 1
            if launch_failures > MAX_LAUNCH_REPAIRS:
                raise
            run, item = put(w, run, item, state="repair", repairs=item["repairs"] + 1,
                            problems=[exc.detail], repair_screens=[])
            continue
        problems += ["지켜야 할 것을 잃었다: " + (f"`{name}` " if len(screens) > 1 else "") + p
                     for name, found in failed.items() for p in found]
        if problems:
            kept_failures += 1
            current = set(problems)
            stalled = stalled + 1 if previous is not None and not current < previous else 0
            previous = current
            run, item = put(w, run, item, state="repair", repairs=item["repairs"] + 1,
                            problems=problems, repair_screens=list(failed))
            if stalled >= MAX_STALLED_REPAIRS or kept_failures >= MAX_KEPT_REPAIRS:
                raise refactor.Stop("repair", f"후보 {item['id']} 수리가 진전되지 않거나 재시도 한도에 닿았다: "
                                    + " · ".join(problems))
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
        run, item = put(w, run, item, state="done", problems=[], repair_screens=[], rounds=rounds, old=None,
                        **done, kept=top["kept"])
    from . import ui_live   # it reads this module's records

    if not ui_live.held(w.rid, item["id"]):   # a live dev server runs from it; it removes the worktree as it stops
        ui_improve.dropped(w.repo, path)
    return run


def built(w: ui_improve.Worker, run: dict) -> dict:
    from . import ui_mockups

    pending = [i for i in run["candidates"]["items"] if i["state"] not in ("done", "dropped")]
    return legacy_built(w, run) if any(i.get("commit") and not i.get("mockups") for i in pending) else ui_mockups.built(w, run)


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
    screen: str = ""
    scope: Literal["current", "all", "problems"] = "current"
    deep: bool = False
    round: int | None = Field(default=None, ge=0)
    batch_id: str = Field(default="", max_length=64)
    linked: bool = False


def stale(repo: Path, run: dict, item: dict) -> None:
    """Refuses a candidate whose files changed on the run's base branch since its base commit, and records the
    latest commit, which `[최신에서 다시 만들기]` moves the run onto. Run outside `_files`: it fetches."""

    if not item.get("commit"):
        return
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
    direct: bool = False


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
                                candidates={**run["candidates"], "depth": depth, "direct": body.direct})
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)


class Marks(BaseModel):
    marks: dict[str, str] | None = None
    progressive: bool = False


def queued_concepts(group: dict, progressive: bool) -> dict:
    items = [{"id": n, "preset": "concept", "concept": concept, "brief": concept["line"], "aim": concept["label"],
              "state": "queued", "repairs": 0, "visual_review": True} for n, concept in enumerate(group["concepts"], 1)]
    return {**group, "items": items, **({"progressive": True} if progressive else {})}


def validated_marks(run: dict, marks: dict) -> dict:
    if "marks" not in run["candidates"]:
        raise HTTPException(409, "이 진단에는 표시할 일 목록이 없다")
    try:
        return ui_actions.marks_shape(marks, ui_actions.everyone(screens_of(run)))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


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
            c = {**c, "marks": validated_marks(run, body.marks)}
        run = ui_improve.update(repo.name, rid, state="stopped", phase="build", stopped=None,
                                candidates=queued_concepts(c, bool(body and body.progressive)))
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
        item = {"id": len(c["items"]) + 1, "preset": "concept", "brief": "", "state": "queued", "repairs": 0,
                "visual_review": True}
        run = ui_improve.update(repo.name, rid, state="stopped", phase="build", stopped=None,   # back to comparing
                                candidates={**c, "focus": None, "items": [*c["items"], item]})
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)


class Expand(BaseModel):
    screen: str | None = None
    round: int = Field(ge=0)


@ui_improve.router.post("/api/ui/runs/{rid}/candidates/{cid}/expand")
def expand(rid: str, cid: int, body: Expand) -> dict:
    """Extend the current revision. The original scope stays intact for adoption and history."""
    repo = current_repo()
    stale(repo, *finished(repo, rid, cid))
    with ui_improve._files:
        run, item = finished(repo, rid, cid)
        if not run["candidates"].get("progressive") or item.get("variants") or not item.get("mockups"):
            raise HTTPException(409, "현재 시안을 확장할 수 없습니다.")
        if body.round != len(item.get("rounds", [])) - 1:
            raise HTTPException(409, "시안이 바뀌었습니다. 최신 회차에서 다시 선택하세요.")
        item.update(ui_preview.extension(screens_of(run), item, body.screen))
        run = ui_improve.update(repo.name, rid, state="stopped", phase="build", stopped=None,
                                candidates=run["candidates"])
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)


def _validate_batch(body, item):
    if (body.round is None or body.scope != "current" or body.pins or body.take or body.deep
            or not body.targets or not item.get("mockups") or body.screen != body.targets[0].screen):
        raise HTTPException(400, "수정 예약은 같은 후보의 한 회차에서 선택한 요소만 보낼 수 있습니다.")
    for target in body.targets:
        if target.screen not in item["mockups"]:
            raise HTTPException(409, "예약한 화면이 바뀌었습니다. 다시 선택하세요.")
        if target.whole or not (target.note.strip() or target.take):
            raise HTTPException(400, "예약한 요소마다 수정할 내용이나 가져올 부분을 지정하세요.")
        donor = target.take
        if donor and (not donor.element or donor.screen != target.screen or donor.round is None):
            raise HTTPException(400, "가져올 원본과 수정할 요소는 같은 화면에서 선택하세요.")


def _validate_revision(body, group, item):
    if body.round is not None and body.round != len(item.get("rounds", [])) - 1:
        raise HTTPException(409, "시안이 바뀌었습니다. 최신 회차에서 다시 선택하세요.")
    if item.get("variants"):   # the live worktree stands on one of them, off the branch
        raise HTTPException(409, "변형 하나를 채택하거나 그만둔 뒤에 고친다")
    if body.batch_id:
        _validate_batch(body, item)
    elif body.linked or any(t.take for t in body.targets):
        raise HTTPException(400, "연결된 상태와 요소별 원본은 수정 예약에서만 지정할 수 있습니다.")
    _validate_revision_content(body, group, item)


def _validate_revision_content(body, group, item):
    if body.scope == "problems":
        if body.round is None or body.screen or body.pins or body.targets or body.take or body.text.strip() or body.deep:
            raise HTTPException(400, "문제 보정은 현재 회차의 검토 결과만 사용합니다.")
        if not (group.get("progressive") and item.get("studio") and item.get("mockups") and item.get("problems")):
            raise HTTPException(409, "현재 시안에서 보정할 문제가 없습니다.")
    elif not body.text.strip() and not body.pins and not body.targets and not body.take:
        raise HTTPException(400, "요청 글을 적거나, 그림에 핀을 찍거나, 요소를 우클릭해라")


def _validate_selection(body, run, item):
    picked = ui_improve.picked(run)
    if run["candidates"].get("progressive") and item.get("mockups"):
        available = item["mockups"]
        chosen = [body.screen, *(p.screen for p in (*body.targets, *body.pins))]
        if body.take:
            chosen.append(body.take.screen)
        if any(n and n not in available for n in chosen):
            raise HTTPException(409, "먼저 이 화면을 만들어 주세요.")
    _validate_element_take(body, item)
    if body.screen and body.screen not in picked or any(p.width not in ui_improve.WIDTHS or p.screen and p.screen not in picked for p in body.pins):
        raise HTTPException(400, "핀과 대상 화면은 고른 화면의 찍은 폭 위에 있어야 한다")


def _validate_element_take(body, item):
    if body.take and body.take.element and (body.scope != "current" or not body.screen
            or body.take.screen != body.screen or len(body.targets) != 1 or body.targets[0].screen != body.screen
            or body.pins or body.targets[0].whole or body.take.element.screen != body.screen
            or body.round is None or body.take.round is None or not item.get("mockups")):
        raise HTTPException(400, "부분 교체는 같은 화면의 대상 하나와 원본 하나를 선택하세요.")


def _revision_request(body, repo, run, cid):
    request = {"text": body.text.strip(), "pins": [{**p.model_dump(), "note": p.note.strip()} for p in body.pins],
               "targets": ui_refine.targets_of(body.targets, run),
               "screen": body.screen, "scope": body.scope, "deep": body.deep,
               **({"take": ui_refine.take_of(body.take, repo, run, cid, screen=body.screen, scope=body.scope)} if body.take else {})}
    if body.batch_id:
        request["batch_id"] = body.batch_id
        request["linked"] = body.linked
        for target, saved in zip(body.targets, request["targets"]):
            if target.take:
                saved["take"] = ui_refine.take_of(target.take, repo, run, cid, screen=target.screen)
    return request


@ui_improve.router.post("/api/ui/runs/{rid}/candidates/{cid}/revise")
def revise(rid: str, cid: int, body: Revision) -> dict:
    """The person's request on a finished candidate — text, pins on its before or after pictures, or both — as the
    next round: a commit on the candidate's branch, shot and checked as the first was."""

    repo = current_repo()
    stale(repo, *finished(repo, rid, cid))
    with ui_improve._files:
        run, item = finished(repo, rid, cid)
        c = run["candidates"]
        _validate_revision(body, c, item)
        _validate_selection(body, run, item)
        request = _revision_request(body, repo, run, cid)
        if body.scope == "problems":
            item.update(ui_preview.extension(screens_of(run), item, None, repair=True))
        else:
            item = {**item, "state": "revise", "from": item.get("commit"), "request": request, "problems": []}
        run = ui_improve.update(repo.name, rid, state="stopped", phase="build", stopped=None, candidates={
            **c, "items": [item if i["id"] == cid else i for i in c["items"]]})
    ui_improve.launch(repo, run)
    return ui_improve.load(repo.name, rid)
