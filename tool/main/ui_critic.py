"""ui_critic — the critique phase of `[화면 개선]` (`docs/plans/ui-improve/0-overview.md`).

A read-only turn sees each picked screen at PC and phone width, with what the detector and the page checks found.
It judges each screen's composition first, then its details; neither is bound to the app's current faces, since
the depth the person picks decides later how much of them a candidate keeps. The phase joins `ui_improve.PHASES`.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import ui_actions, ui_improve, ui_visual
from .ui_improve import LABEL, LABELLED, SEEN, TIERS, WIDTHS, Validation, _text


WHY = 800
DETAIL = 600


def composed(value, names: set[str], *, controls=None) -> dict:
    """Check all verdicts, numbering actions in screen order when controls are available."""
    if not isinstance(value, list):
        raise ValueError("`composition` 은 화면별 판정 목록이다")
    validation = Validation()
    out = {}
    for n, v in enumerate(value, 1):
        if not isinstance(v, dict):
            validation.errors.append(f"`composition[{n}]` 은 객체다")
            continue
        name = v.get("screen")
        known = isinstance(name, str) and name in names
        prefix = name if known else f"composition[{n}]"
        if not known or name in out:
            validation.errors.append(f"`composition[{n}].screen` 은 찍은 화면마다 하나씩이다")
        if not isinstance(v.get("wrong"), bool):
            validation.errors.append(f"`{prefix}.wrong` 은 참·거짓이다")
        label = validation.check(_text, v.get("label"), f"{prefix}.label", LABEL)
        why = validation.check(_text, v.get("why"), f"{prefix}.why", WHY)
        actions = v.get("actions")
        if controls is not None:
            actions = validation.check(ui_actions.actions_shape, actions, prefix, controls[name] if known else [], 1)
        if known:
            out[name] = {"wrong": v.get("wrong"), "label": label, "why": why, "actions": actions}
    for name in sorted(names - out.keys()):
        validation.errors.append(f"`composition` 에 `{name}` 화면이 빠졌다")
    validation.finish()
    if controls is not None:
        first = 1
        for name in controls:
            for action in out[name]["actions"]:
                action["id"] = first
                first += 1
    return out


def critique_shape(value, controls: dict[str, list[list[str]]], screens=()) -> tuple[dict, list[dict]]:
    if not isinstance(value, dict):
        raise ValueError("`ui-critique` 는 객체다")
    validation = Validation()
    composition = validation.check(composed, value.get("composition"), set(controls), controls=controls)
    out = validation.check(findings_shape, value, controls, screens)
    validation.finish()
    return composition, out


def findings_shape(value, controls, screens=()):
    if not isinstance(value, dict):
        raise ValueError("Expected an object with findings")
    validation = Validation()
    fixed = {s["name"]: s["size"][0] for s in screens if s.get("size")}
    findings = value.get("findings")
    if not isinstance(findings, list):
        validation.errors.append("`findings` 는 발견의 목록이다 (없으면 빈 목록)")
        findings = []
    out = []
    for n, f in enumerate(findings, 1):
        if not isinstance(f, dict):
            validation.errors.append(f"`findings[{n}]` 는 객체다")
            continue
        if f.get("tier") not in TIERS:
            validation.errors.append(f"{n}번째 발견의 `tier` 는 floor, reflex, finish 중 하나다")
        if not isinstance(f.get("screen"), str) or f["screen"] not in controls:
            validation.errors.append(f"{n}번째 발견의 `screen` 이 찍은 화면에 없다")
        if f.get("width") not in WIDTHS and (not isinstance(f.get("width"), int)
                                             or f["width"] != fixed.get(str(f.get("screen")))):
            validation.errors.append(f"{n}번째 발견의 `width` 가 찍은 화면에 없다")
        out.append({"source": "critic", "tier": f.get("tier"), "screen": f.get("screen"), "widths": [f.get("width")],
                    "label": validation.check(_text, f.get("label"), f"{n}.label", LABEL),
                    "what": validation.check(_text, f.get("what"), f"{n}.what", DETAIL),
                    "fix": validation.check(_text, f.get("fix"), f"{n}.fix", DETAIL)})
    validation.finish()
    return out


def critique_text(screens: list[dict], shown: list[tuple[str, int, Path]], controls: dict) -> str:
    mechanical = [{"screen": s["name"], **{k: f[k] for k in ("tier", "what", "widths")}}
                  for s in screens for f in s["findings"]]
    return ("Judge these screens of an existing app from their screenshots, attached in this order:\n\n"
            + "\n".join(f"{i}. screen `{name}` at {width}px" for i, (name, width, _) in enumerate(shown, 1))
            + "\n\nThe screens and their paths: "
            + json.dumps([{k: s[k] for k in ("name", "path", "surface", "state_of") if k in s}
                          for s in screens], ensure_ascii=False)
            + "\nTrace the first task. Flag duplicate entry points for the same intent and target, visual drift "
            "between related states and weak art direction. Preserve useful empty space on passive surfaces."
            + "\n\nWhat the detector and the page checks already found (settled; do not repeat them):\n\n"
            + json.dumps(mechanical, ensure_ascii=False)
            + "\n\nList what a person can do on each screen — save a key, sign out, open a video — each tied to the "
            "controls that do it, by keys copied from that screen's controls below (a control's keys are joined by "
            "` · `; any one finds it). One action may take several controls, as a PC and a phone version of it.\n\n"
            + "\n\n".join(f"Controls of `{name}`:\n{ui_actions.listed(keys)}" for name, keys in controls.items())
            + "\n\nEnd with a fenced block labelled `ui-critique`: "
            '{"composition": [{"screen": "<name>", "wrong": true | false, "label": "...", "why": "what the screen '
            'leads with, what it carries its purpose does not need, whether PC and phone are two layouts", "actions": '
            '[{"do": "what a person can do here, in a few words", "where": "the control that does it now and where '
            'it sits, in a few words", "keys": ["one or more keys of the controls that do it, copied from the '
            'list"]}]}, one per '
            'screen], "findings": [{"screen": "<name>", "width": <attached width for this screen>, "tier": '
            '"floor | reflex | finish", "label": "...", "what": "...", "fix": "..."}, empty when nothing is left]}. '
            + f"Character limits: `label` {LABEL}, `why` {WHY}, `what` {DETAIL}, `fix` {DETAIL}, `do` {ui_actions.DO}. "
            + LABELLED + '\n')


def review_batch(w, run, screens, kept):
    shown = [(s["name"], ui_improve.viewport(s, width)[0], Path(s["shots"][str(width)]))
             for s in screens for width in (SEEN[:1] if s.get("size") else SEEN)]
    controls = {s["name"]: ui_actions.keyed(kept.get(s["name"], {})) for s in screens}
    return ui_improve.asked(
        w, run, "critique", critique_text(screens, shown, controls), "ui-critique",
        lambda v: critique_shape(v, controls, screens), tuple(p for *_, p in shown), tools="", isolate=True)


def _check_consistency(w, run, screens, composition, found):
    actions = (a for s in screens for a in composition[s["name"]]["actions"])
    for number, action in enumerate(actions, 1):
        action["id"] = number
    summary = [{"screen": s["name"], "width": ui_improve.viewport(s, SEEN[0])[0],
                "why": composition[s["name"]]["why"],
                "issues": [f.get("label", f["what"]) for f in found if f["screen"] == s["name"]]}
               for s in screens]
    prompt = ("Judge only cross-screen consistency. Representative desktop or fixed window images follow "
              "the summary order. Report only new inconsistencies. End with a fenced ui-critique block "
              '{"findings":[{"screen":"name","width":1920,"tier":"floor | reflex | finish",'
              '"label":"...","what":"...","fix":"..."}]} or an empty findings list. '
              + f"Allowed widths: {', '.join(map(str, WIDTHS))} or the screen's listed fixed width. "
              + f"Character limits: `label` {LABEL}, `what` {DETAIL}, `fix` {DETAIL}. "
              + LABELLED + "\n" + json.dumps(summary, ensure_ascii=False))
    images = tuple(Path(s["shots"][str(SEEN[0])]) for s in screens)
    found.extend(ui_improve.asked(w, run, "critique:consistency", prompt, "ui-critique",
                                 lambda v: findings_shape(v, composition, screens), images, tools="", isolate=True))


def critiqued(w: ui_improve.Worker, run: dict) -> dict:
    screens, kept = ui_improve.critique_evidence(w, run)
    capture_order = screens  # Ready scripts may depend on preceding routes during verification.
    order = ui_improve.picked(run)
    if order:
        screens = sorted(screens, key=lambda s: order.index(s["name"]) if s["name"] in order else len(order))
    composition, found = {}, []
    groups = list(ui_visual.batches(screens, ui_improve.MAX_IMAGES))
    for group in groups:
        verdicts, issues = review_batch(w, run, group, kept)
        composition.update(verdicts)
        found.extend(issues)
    if len(groups) > 1:
        _check_consistency(w, run, screens, composition, found)
    screens = [{**s, "composition": composition[s["name"]],
                "findings": ui_improve.merged([*s["findings"], *(f for f in found if f["screen"] == s["name"])])}
               for s in capture_order]
    c = run.get("candidates")
    if c and c.get("direct") and not c["depth"]:
        depth = "recompose" if any(s["composition"]["wrong"] for s in screens) else "polish"
        return w.note(screens=screens, candidates=dict(c, depth=depth), phase="identity")
    if c and c["depth"]:   # its depth was picked with its screens, after a diagnosis: the concepts come next
        return w.note(screens=screens, phase="identity")
    ui_improve.removed(w.repo, w.rid)
    if c:   # screens picked at the profile: the person picks the depth, the verdicts in view
        return w.note(screens=screens, phase="depth", state="waiting")
    return w.note(screens=screens, phase="done", state="done")


ui_improve.PHASES.update(critique=critiqued)
