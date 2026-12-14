"""ui_critic — the critique phase of `[화면 개선]` (`docs/plans/ui-improve/0-overview.md`).

A read-only turn sees each picked screen at PC and phone width, with what the detector and the page checks found.
It judges each screen's composition first, then its details; neither is bound to the app's current faces, since
the depth the person picks decides later how much of them a candidate keeps. The phase joins `ui_improve.PHASES`.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import ui_actions, ui_improve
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


def critique_shape(value, controls: dict[str, list[list[str]]]) -> tuple[dict, list[dict]]:
    if not isinstance(value, dict):
        raise ValueError("`ui-critique` 는 객체다")
    validation = Validation()
    composition = validation.check(composed, value.get("composition"), set(controls), controls=controls)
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
        if f.get("width") not in WIDTHS:
            validation.errors.append(f"{n}번째 발견의 `width` 가 찍은 화면에 없다")
        out.append({"source": "critic", "tier": f.get("tier"), "screen": f.get("screen"), "widths": [f.get("width")],
                    "label": validation.check(_text, f.get("label"), f"{n}.label", LABEL),
                    "what": validation.check(_text, f.get("what"), f"{n}.what", DETAIL),
                    "fix": validation.check(_text, f.get("fix"), f"{n}.fix", DETAIL)})
    validation.finish()
    return composition, out


def critique_text(screens: list[dict], shown: list[tuple[str, int, Path]], controls: dict) -> str:
    mechanical = [{"screen": s["name"], **{k: f[k] for k in ("tier", "what", "widths")}}
                  for s in screens for f in s["findings"]]
    return ("Judge these screens of an existing app from their screenshots, attached in this order:\n\n"
            + "\n".join(f"{i}. screen `{name}` at {width}px" for i, (name, width, _) in enumerate(shown, 1))
            + "\n\nThe screens and their paths: "
            + json.dumps([{"name": s["name"], "path": s["path"]} for s in screens], ensure_ascii=False)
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
            'screen], "findings": [{"screen": "<name>", "width": <one of ' + ", ".join(map(str, SEEN)) + '>, "tier": '
            '"floor | reflex | finish", "label": "...", "what": "...", "fix": "..."}, empty when nothing is left]}. '
            + f"Character limits: `label` {LABEL}, `why` {WHY}, `what` {DETAIL}, `fix` {DETAIL}, `do` {ui_actions.DO}. "
            + LABELLED + '\n')


def critiqued(w: ui_improve.Worker, run: dict) -> dict:
    screens, kept = ui_improve.critique_evidence(w, run)
    shown = [(s["name"], width, Path(s["shots"][str(width)])) for s in screens for width in SEEN][:ui_improve.MAX_IMAGES]
    controls = {s["name"]: ui_actions.keyed(kept.get(s["name"], {})) for s in screens}
    composition, found = ui_improve.asked(
        w, run, "critique", critique_text(screens, shown, controls), "ui-critique",
        lambda v: critique_shape(v, controls), tuple(p for *_, p in shown))
    screens = [{**s, "composition": composition[s["name"]],
                "findings": ui_improve.merged([*s["findings"], *(f for f in found if f["screen"] == s["name"])])}
               for s in screens]
    c = run.get("candidates")
    if c and c["depth"]:   # its depth was picked with its screens, after a diagnosis: the concepts come next
        return w.note(screens=screens, phase="identity")
    ui_improve.removed(w.repo, w.rid)
    if c:   # screens picked at the profile: the person picks the depth, the verdicts in view
        return w.note(screens=screens, phase="depth", state="waiting")
    return w.note(screens=screens, phase="done", state="done")


ui_improve.PHASES.update(critique=critiqued)
