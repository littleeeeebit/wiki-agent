"""ui_actions — what a `[화면 개선]` candidate must keep, held by actions (plan: "Kept check").

The critic lists what a person can do on each screen (save a key, sign out, open a video), each tied to the keys
that find its elements: a test id, a name, an href, an aria label, an id, a title, a placeholder or its text, never
its place among its kind. The kept record's `elements` carries every such key per control. The identity turn marks
each action `keep`, `hide` or `drop`; the person confirms the marks with the concepts. A candidate then fails only
for a `keep` action no longer on the page, or a `hide` one that cannot be reached: a builder that folds an action
names the control that opens it, and the shot clicks that control and looks for the action there. Test ids, the
keys the project's tests or scripts name, and terms and consent links stay whatever the mark.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from .ui_improve import ATTRS, _text

MARKS = {"keep": "남김", "hide": "숨겨도 됨", "drop": "빼도 됨"}
LISTED = 200          # controls of a screen the critic is shown, at most
CLICK_MS = 3000       # how long the reach check waits for an opener to be clickable
TERMS = re.compile(r"terms|privacy|consent|legal|cookie|약관|개인정보|동의", re.I)
# Where a project keeps the tests and scripts that find its controls by name.
QUERYING = (":(glob)**/*test*/**", ":(glob)**/*test*", ":(glob)**/*spec*", ":(glob)**/e2e/**", ":(glob)scripts/**")


def keyed(records: dict) -> list[list[str]]:
    """Each control's keys, once, across a screen's kept records by width (a phone menu's controls included)."""

    seen: dict[tuple, list[str]] = {}
    for record in records.values():
        for keys, _ in record.get("elements", []):
            seen.setdefault(tuple(keys), keys)
    return list(seen.values())


def listed(controls: list[list[str]]) -> str:
    return "\n".join("- " + " · ".join(keys) for keys in controls[:LISTED]) or "(none)"


def actions_shape(value, screen: str, controls: list[list[str]], first: int) -> list[dict]:
    """A screen's actions as the critic lists them, numbered from `first` across the run; every key is one the
    screen's controls carry."""

    known = {k for keys in controls for k in keys}
    if not isinstance(value, list):
        raise ValueError(f"`{screen}` 의 `actions` 는 할 수 있는 일의 목록이다 (없으면 빈 목록)")
    out = []
    for n, a in enumerate(value, first):
        keys = a.get("keys") if isinstance(a, dict) else None
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k in known for k in keys):
            raise ValueError(f"`{screen}` 의 {n - first + 1}번째 일의 `keys` 는 목록에 있는 컨트롤의 키다")
        where = a.get("where")   # where it sits now, for the person's table; a critic that leaves it out is fine
        out.append({"id": n, "do": _text(a.get("do"), f"{screen}.do", 80), "keys": list(dict.fromkeys(keys)),
                    **({"where": where.strip()[:60]} if isinstance(where, str) and where.strip() else {})})
    return out


def marks_shape(value, actions: list[dict]) -> dict[str, str]:
    """`{action id: keep | hide | drop}` for every action, keyed by the id as a string (JSON's keys are)."""

    ids = {str(a["id"]) for a in actions}
    if not isinstance(value, dict) or set(map(str, value)) != ids or not all(
            isinstance(m, str) and m in MARKS for m in value.values()):
        raise ValueError("`marks` 는 할 수 있는 일마다 keep, hide, drop 중 하나다")
    return {str(k): m for k, m in value.items()}


def folded_shape(value, marks: dict[str, str]) -> list[dict]:
    """The builder's `folded`: each `hide` action it put behind a control, with one key of that control."""

    if value is None:
        return []
    if not isinstance(value, list) or not all(
            isinstance(f, dict) and marks.get(str(f.get("action"))) == "hide" and isinstance(f.get("opener"), str)
            and f["opener"].partition(":")[0] in (*ATTRS, "text") and f["opener"].partition(":")[2].strip()
            for f in value):
        raise ValueError("`folded` 는 숨겨도 되는 일과 그것을 여는 컨트롤의 키다 ({\"action\": 번호, \"opener\": "
                         "\"label:메뉴\"})")
    return [{"action": int(f["action"]), "opener": f["opener"]} for f in value]


def of(screen: dict) -> list[dict]:
    """A screen's actions, as the critic listed them with its composition verdict."""

    return (screen.get("composition") or {}).get("actions") or []


def everyone(screens: list[dict]) -> list[dict]:
    return [a for s in screens for a in of(s)]


def marked(screens: list[dict], kept: dict) -> bool:
    """Whether a run's screens can be held by actions: each diagnosed with its actions, from a kept record that
    carries its controls' keys. A run diagnosed before them keeps the old check of every element."""

    return all("actions" in (s.get("composition") or {})
               and all("elements" in record for record in kept.get(s["name"], {}).values()) for s in screens)


def refolded(old: list[dict], new: list[dict], screen: dict) -> list[dict]:
    """A candidate's folded list after a change to one screen: that screen's entries replaced by `new`."""

    ids = {a["id"] for a in of(screen)}
    return [f for f in old if f["action"] not in ids] + new


def marked_text(screens: list[dict], marks: dict[str, str]) -> str:
    """What a builder is held to: the actions with their marks, and how to fold one."""

    many = len(screens) > 1
    lines = [f"{a['id']}. " + (f"[{s['name']}] " if many else "") + f"{a['do']} — `{marks[str(a['id'])]}` — keys: "
             + ", ".join(a["keys"]) for s in screens for a in of(s)]
    return ("What a person can do on these screens, each found by any one of its keys, with its mark:\n\n"
            + ("\n".join(lines) or "(none)")
            + "\n\n`keep`: stays on the page at every width; its wording may change while another of its keys still "
            "finds it. `hide`: may fold behind a control (a menu, a disclosure, a tab); when you fold one, add it to "
            'the `ui-candidate` block as `"folded": [{"action": <number>, "opener": "<one key of the control that '
            'opens it>"}]` — the check clicks that control and looks for the action there. `drop`: may go. '
            "Whatever the mark, keep every `data-testid`, every control the project's tests or scripts name, and the terms and consent links. Keys read `kind:value`, the kind one of "
            + ", ".join((*ATTRS, "text")) + ".")


def always(record: dict, queried: set[str]) -> set[str]:
    """The keys of a before record that stay whatever the marks: test ids, keys the project's tests or scripts
    name, and the href of a terms or consent link."""

    out = set()
    for keys, _ in record.get("elements", []):
        out.update(k for k in keys if k.startswith("testid:") or k in queried)
        href = next((k for k in keys if k.startswith("href:")), None)
        if href and any(TERMS.search(k) for k in keys if k.startswith(("href:", "text:", "label:"))):
            out.add(href)
    return out


def queried(path: Path, records: dict) -> set[str]:
    """The keys of `records`' controls whose value the worktree `path`'s tests or scripts name, read by one
    search of the tracked files for fixed strings (values under three characters, a bare `/` or `#`, name
    nothing)."""

    values: dict[str, set[str]] = {}   # one value may be several keys: `name="email" id="email"`
    for record in records.values():
        for keys, _ in record.get("elements", []):
            for k in keys:
                kind, _, v = k.partition(":")
                if kind in ("name", "id", "label", "testid") and len(v) >= 3 and "\n" not in v:
                    values.setdefault(v, set()).add(k)
    if not values:
        return set()
    found = subprocess.run(["git", "grep", "-F", "-o", "-h", "-I", "--no-color", "-f", "-", "--", *QUERYING],
                           cwd=path, input="\n".join(values), capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=60)
    if found.returncode not in (0, 1):   # 1 is no match
        raise RuntimeError(f"테스트와 스크립트에서 키를 찾지 못했다: {found.stderr[:300]}")
    return {k for v in set(found.stdout.splitlines()) for k in values.get(v, ())}


def locate(page, key: str):
    kind, _, value = key.partition(":")
    found = page.get_by_text(value, exact=True) if kind == "text" else \
        page.locator(f"[{ATTRS[kind]}={json.dumps(value, ensure_ascii=False)}]")
    return found.filter(visible=True).first


def reacher(openers: list[str], read: str, settle) -> callable:
    """`reach(page, load)` for `ui_improve.shoot`: each opener clicked on the page as loaded (`load` again between
    two), and the keys shown after it, or `None` where the opener was not there to click."""

    def reach(page, load) -> dict:
        out = {}
        for n, key in enumerate(openers):
            if n:
                load()
            try:
                locate(page, key).click(timeout=CLICK_MS)
            except Exception:   # not on the page at this width, or never clickable  # noqa: BLE001
                out[key] = None
                continue
            settle(page)
            out[key] = sorted({k for keys, shown in page.evaluate(read)["elements"] if shown for k in keys})
        return out

    return reach


def missed(actions: list[dict], marks: dict[str, str], folded: list[dict], before: dict, after: dict,
           kept: set[str]) -> list[str]:
    """What `after`, one width's record, lost against `before`, the same width's as the screen was: a `keep`
    action gone, a `hide` one out of reach — hidden where it showed with no opener named, or folded behind one that
    does not bring it out — and a key that stays whatever the marks. A `hide` action already hidden in `before` and
    still in the page is as it was."""

    keys = {k for ks, _ in after.get("elements", []) for k in ks}
    had = {k for ks, _ in before.get("elements", []) for k in ks}
    shown = {k for ks, s in after.get("elements", []) if s for k in ks}
    was = {k for ks, s in before.get("elements", []) if s for k in ks}
    opener = {f["action"]: f["opener"] for f in folded}
    out = []
    for a in actions:
        own, mark = set(a["keys"]), marks[str(a["id"])]
        if not own & had:
            continue
        if mark == "keep" and not own & keys:
            out.append(f"남길 일 「{a['do']}」 이(가) 페이지에 없다")
        elif mark == "hide" and not own & shown and a["id"] in opener:
            if not own & set((after.get("reached") or {}).get(opener[a["id"]]) or ()):
                out.append(f"접은 일 「{a['do']}」 이(가) `{opener[a['id']]}` 를 눌러도 나오지 않는다")
        elif mark == "hide" and not own & shown and (own & was or not own & keys):
            out.append(f"숨겨도 되는 일 「{a['do']}」 에 닿을 수 없다 — 접었다면 여는 컨트롤을 `folded` 에 적는다")
    out += [f"`{k}` 이(가) 사라졌다 (표시와 상관없이 남는다)" for k in sorted(kept - keys)]
    return out
