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

import html
import json
import math
import re
import subprocess
from collections import Counter
from pathlib import Path

from .ui_improve import ATTRS, Validation, _text

DO = 80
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
    validation = Validation()
    for n, a in enumerate(value, first):
        prefix = f"{screen}.actions[{n - first + 1}]"
        if not isinstance(a, dict):
            validation.errors.append(f"`{prefix}` 는 객체다")
            continue
        action = validation.check(_text, a.get("do"), f"{prefix}.do", DO)
        keys = a.get("keys")
        if not isinstance(keys, list) or not keys:
            validation.errors.append(f"`{prefix}.keys` 는 컨트롤 키의 비어 있지 않은 목록이다")
            continue
        for i, key in enumerate(keys, 1):
            if not isinstance(key, str) or key not in known:
                validation.errors.append(f"`{prefix}.keys[{i}]` 가 컨트롤 목록에 없다")
        where = a.get("where")
        out.append({"id": n, "do": action, "keys": list(dict.fromkeys(k for k in keys if isinstance(k, str))),
                    **({"where": where.strip()[:60]} if isinstance(where, str) and where.strip() else {})})
    validation.finish()
    return out


def marks_shape(value, actions: list[dict]) -> dict[str, str]:
    """One mark per action, keyed by string id."""
    ids = {str(a["id"]) for a in actions}
    if not isinstance(value, dict):
        raise ValueError("`marks` 는 번호별 객체다")
    validation = Validation()
    marks = {str(k): m for k, m in value.items()}
    for key in sorted(ids - marks.keys()):
        validation.errors.append(f"`marks.{key}` 가 빠졌다")
    for key, mark in marks.items():
        if key not in ids:
            validation.errors.append(f"`marks.{key}` 는 없는 번호다")
        if not isinstance(mark, str) or mark not in MARKS:
            validation.errors.append(f"`marks.{key}` 는 keep, hide, drop 중 하나다")
    validation.finish()
    return marks


def folded_shape(value, marks: dict[str, str]) -> list[dict]:
    """Each hidden action and the control that opens it."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("`folded` 는 목록이다")
    validation = Validation()
    hide_ids = sorted((k for k, m in marks.items() if m == "hide"), key=lambda s: (int(s) if s.isdigit() else 0, s))
    hint = f" (허용: {', '.join(hide_ids)})" if hide_ids else " (`hide` 항목이 없으므로 `folded` 는 `[]` 여야 한다)"
    for n, item in enumerate(value, 1):
        if not isinstance(item, dict):
            validation.errors.append(f"`folded[{n}]` 는 객체다")
            continue
        if marks.get(str(item.get("action"))) != "hide":
            validation.errors.append(f"`folded[{n}].action` 은 숨겨도 되는(`hide`) 일의 번호다{hint}")
        key = item.get("opener")
        if not isinstance(key, str) or key.partition(":")[0] not in (*ATTRS, "text") or not key.partition(":")[2].strip():
            validation.errors.append(f"`folded[{n}].opener` 는 여는 컨트롤의 키다 (예: label:메뉴)")
    validation.finish()
    return [{"action": int(f["action"]), "opener": f["opener"]} for f in value]


def of(screen: dict) -> list[dict]:
    """A screen's actions, as the critic listed them with its composition verdict."""

    return (screen.get("composition") or {}).get("actions") or []


def everyone(screens: list[dict]) -> list[dict]:
    return [a for s in screens for a in of(s)]


def moved_actions(targets, screens, marks, before, after):
    """Follow a selected, uniquely identified control between two explicitly edited screens."""
    from .ui_consistency import feature_counts

    selected = {(t["screen"], t["picked_feature"]) for t in targets if t.get("picked_feature") and t.get("note")}
    if len(after) < 2 or not selected:
        return {}
    old = {n: feature_counts(before[n]) for n in after}
    new = {n: feature_counts(source) for n, source in after.items()}
    moves = {}
    for name, feature in selected:
        if (name not in old or old[name][feature] != 1 or new[name][feature]
                or sum(row[feature] for row in old.values()) != 1 or sum(row[feature] for row in new.values()) != 1):
            continue
        owners = [(s["name"], str(a["id"])) for s in screens for a in of(s) if "feature:" + feature in a["keys"]]
        if len(owners) != 1 or owners[0][0] != name:
            continue
        _, key = owners[0]
        if marks.get(key) == "keep":
            moves[key] = next(n for n in new if new[n][feature])
    return moves


def moved_keys(action):
    return {k for k in action["keys"] if k.startswith(("feature:", "name:"))} if action.get("moved_from") else set()


def valid_box(box) -> bool:
    return (isinstance(box, list) and len(box) == 4
            and all(isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v) for v in box)
            and box[2] > 0 and box[3] > 0)


def box_rows(picture: Path) -> list:
    try:
        sidecar = picture.with_suffix(".boxes.json")
        if sidecar.resolve().parent != picture.parent.resolve():
            return []
        rows = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, list) and len(r) >= 7 and valid_box(r[:4])
            and all(isinstance(v, str) for v in r[4:8])]


def box_attributes(row):
    return dict(re.findall(r'\s([\w-]+)="([^"]*)"', row[7].split(">", 1)[0])) if len(row) >= 8 else {}


def legacy_boxes(picture: Path) -> dict:
    """Prefer explicit attributes over inferred labels, then the smallest box per key."""
    attrs = {attr: kind for kind, attr in ATTRS.items()}
    explicit, inferred = {}, {}
    for row in box_rows(picture):
        if len(row) < 8:
            continue
        box = row[:4]
        attributes = box_attributes(row)
        control = (row[5] in ("input", "textarea", "select", "button", "a", "summary")
                   or attributes.get("role") in ("button", "link", "tab", "menuitem", "switch", "checkbox")
                   or "data-testid" in attributes)
        keys = [(explicit, f"{attrs[k]}:{html.unescape(v)}") for k, v in attributes.items() if k in attrs]
        if control and row[6]:
            keys.append((inferred, "text:" + " ".join(str(row[6]).split())[:80]))
            # BOXES uses aria-label for controls without innerText, even if outerHTML cuts it off.
            if "aria-label" not in attributes:
                keys.append((inferred, f"label:{row[6]}"))
        for index, key in keys:
            if key not in index or box[2] * box[3] < index[key][2] * index[key][3]:
                index[key] = box
    return {**inferred, **explicit}


def _picture(raw_path, folder):
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    try:
        picture = Path(raw_path).resolve()
        if not picture.is_relative_to(folder) or picture.suffix.lower() != ".png" or not picture.is_file():
            return None
        with picture.open("rb") as image:
            header = image.read(24)
        if len(header) == 24 and header.startswith(b"\x89PNG\r\n\x1a\n"):
            w, h = int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big")
            if w and h:
                return picture, w, h
    except (OSError, ValueError, RuntimeError):
        return None


def _matched_boxes(keys, matches, elements, boxes, legacy):
    if boxes is not None:
        raw = [boxes[i] for i in matches if i < len(boxes)]
    elif matches:
        raw = []
        for i in matches:
            own = keys.intersection(elements[i][0], legacy)
            if own:
                raw.append(legacy[min(own, key=lambda k: (k.startswith("text:"), k))])
    else:
        raw = [legacy[k] for k in sorted(keys) if k in legacy]
    return raw


def _rectangles(raw, w, h):
    rects = []
    for box in raw:
        if not valid_box(box):
            continue
        x, y, bw, bh = box
        left, top = max(0, x), max(0, y)
        right, bottom = min(w, x + bw), min(h, y + bh)
        rect = [left / w, top / h, (right - left) / w, (bottom - top) / h]
        if right > left and bottom > top and rect not in rects:
            rects.append(rect)
    return rects


def action_boxes(screen: dict, records: dict, widths: tuple, folder: Path) -> dict:
    actions = {str(a["id"]): set(a["keys"]) for a in of(screen)}
    visible = {key: [] for key in actions}
    shots, result = screen.get("shots", {}), {}
    fixed = screen.get("size")
    for width in ([fixed[0]] if fixed else widths):
        label = str(width)
        source = label if label in shots or not fixed else next(iter(shots), label)
        record = records.get(source, {})
        elements = record.get("elements", [])
        boxes = record.get("element_boxes")
        picture_info = _picture(shots.get(source), folder)
        if not picture_info:
            continue
        picture, w, h = picture_info
        legacy = legacy_boxes(picture) if boxes is None else {}
        positions = {}
        for aid, keys in actions.items():
            matches = [i for i, (own, shown) in enumerate(elements) if shown is True and keys.intersection(own)]
            if "elements" in record and not matches:
                continue
            raw = _matched_boxes(keys, matches, elements, boxes, legacy)
            rects = _rectangles(raw, w, h)
            if matches or rects:
                visible[aid].append(label)
                if rects:
                    positions[aid] = rects
        result[label] = {"size": [w, h], "actions": positions}
    return {"widths": result, "visible_at": visible}


def marked(screens: list[dict], kept: dict) -> bool:
    """Whether a run's screens can be held by actions: each diagnosed with its actions, from a kept record that
    carries its controls' keys. A run diagnosed before them keeps the old check of every element."""

    return all("actions" in (s.get("composition") or {})
               and all("elements" in record for record in kept.get(s["name"], {}).values()) for s in screens)


def refolded(old: list[dict], new: list[dict], screen: dict) -> list[dict]:
    """A candidate's folded list after a change to one screen: that screen's entries replaced by `new`."""

    ids = {a["id"] for a in of(screen)}
    return [f for f in old if f["action"] not in ids] + new


def adopted_contract_text(screens: list[dict], marks: dict[str, str]) -> str:
    """Production actions use durable keys, never a framework's per-render IDs."""
    lines = ["Keep data-testid, selectors used by tests or scripts, href routes and terms and consent links.",
             "keep = visible at every width, hide = reachable through a working opener, drop = optional."]
    for screen in screens:
        for action in of(screen):
            keys = [key for key in action["keys"] if not re.match(r"id:(?:base-ui-|radix-|:r|_r_)", key)]
            suffix = f" — {', '.join(keys)}" if keys else ""
            lines.append(f"[{screen['name']}] {action['do']} — {marks[str(action['id'])]}{suffix}")
    return "\n".join(lines)


def marked_text(screens: list[dict], marks: dict[str, str]) -> str:
    """What a builder is held to: the actions with their marks, and how to fold one."""

    many = len(screens) > 1
    lines = [f"{a['id']}. " + (f"[{s['name']}] " if many else "") + f"{a['do']} — `{marks[str(a['id'])]}` — keys: "
             + ", ".join(a["keys"]) for s in screens for a in of(s)]
    return ("What a person can do on these screens, each found by any one of its keys, with its mark:\n\n"
            + ("\n".join(lines) or "(none)")
            + "\n\n`keep`: stays visible wherever originally visible. A shared destination alone cannot identify "
            "a contextual action with its own key. Present each intent once per target. "
            "`hide`: may fold behind a control (a menu, a disclosure, a tab); when you fold one, add it to "
            'the `ui-candidate` block as `"folded": [{"action": <number>, "opener": "<one key of the control that '
            'opens it>"}]` — one click must expose the action. If a compact layout puts the opener inside '
            'a collapsed panel, give its outer button type="button", aria-controls and aria-expanded. '
            'The exact key must be on the control. text: means its entire whitespace-normalized text, '
            'including nested captions. Keep explanations alongside it using aria-describedby. Only actions marked `hide` '
            'may appear in `folded`; never list `keep` or `drop` actions, and use `"folded": []` when no action on '
            'this screen is marked `hide`. `drop`: may go. '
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


def open_control(page, key: str):
    kind, _, value = key.partition(":")
    found = page.get_by_text(value, exact=True) if kind == "text" else \
        page.locator(f"[{ATTRS[kind]}={json.dumps(value, ensure_ascii=False)}]")
    # A captured state can start in a modal. Leave it like a user before reaching a background action.
    if page.locator("dialog:modal").count() == 1:
        inside = found.and_(page.locator("dialog:modal *"))
        if inside.count():
            found = inside
        elif found.count():
            page.keyboard.press("Escape")
    # A responsive inspector can be offscreen yet still count as visible to Playwright.
    # Follow only an explicit, unambiguous disclosure. Never guess links or form actions.
    trigger = 'button[type="button"][aria-expanded="false"][aria-controls]'
    panel = found.evaluate_all("""(matches, trigger) => {
      const shown = el => {
        const r = el.getBoundingClientRect()
        return el.checkVisibility({opacityProperty:true,visibilityProperty:true}) &&
          r.width && r.height && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth
      }
      if (!matches.length || matches.some(shown)) return null
      const owners = [...document.querySelectorAll(trigger)].filter(button => {
        const panel = document.getElementById(button.getAttribute('aria-controls'))
        return panel && shown(button) && !panel.contains(button) && matches.some(el => panel.contains(el))
      })
      return owners.length === 1 ? owners[0].getAttribute('aria-controls') : null
    }""", trigger)
    if panel:
        page.locator(f"{trigger}[aria-controls={json.dumps(panel, ensure_ascii=False)}]:visible").click(timeout=CLICK_MS)
    found.filter(visible=True).first.click(timeout=CLICK_MS)


def reacher(openers: list[str], read: str, settle) -> callable:
    """`reach(page, load)` for `ui_improve.shoot`: each opener clicked on the page as loaded (`load` again between
    two), and the keys shown after it, or `None` where the opener was not there to click."""

    def reach(page, load) -> dict:
        out = {}
        for n, key in enumerate(dict.fromkeys(openers)):
            if n:
                load()
            try:
                open_control(page, key)
            except Exception:   # not on the page at this width, or never clickable  # noqa: BLE001
                out[key] = None
                continue
            settle(page)
            out[key] = sorted({k for keys, shown in page.evaluate(read)["elements"] if shown for k in keys})
        return out

    return reach


def action_keys(action, actions):
    """Keep a contextual link distinct from a navigation link to the same destination."""
    own = set(action["keys"])
    shared = {key for other in actions if other["id"] != action["id"]
              for key in other["keys"] if key.startswith("href:")}
    return own - shared or own


def duplicates(before, after):
    """Compare visible controls and link totals. Renaming a second shortcut does not make it a new action."""
    def counts(record):
        result = Counter()
        for keys, shown in record.get("elements", []):
            if not shown:
                continue
            target = next((k for k in keys if k.startswith("href:")), None)
            label = next((k for k in keys if k.startswith(("label:", "text:"))), "")
            if target and (target == "href:#" or not label):
                continue
            target = target or next((k for k in keys if k.startswith(("controls:", "part:"))), None)
            target = target or next((k for k in keys if k.startswith(("id:", "testid:"))), None)
            if target:
                result[target, label.partition(":")[2].strip().casefold()] += 1
        return result

    def links(controls):
        totals = Counter()
        for (target, _), n in controls.items():
            if target.startswith("href:"):
                totals[target] += n
        return totals

    original, current = counts(before), counts(after)
    repeated = {(target, label): n for (target, label), n in current.items() if n > max(1, original[target, label])}
    issues = [f"중복 조작 {label} ({target}) · {n}개" for (target, label), n in repeated.items()]
    prior, reported = links(original), links(repeated)
    for target, n in links(current).items():
        if target in prior and n > prior[target] and target not in reported:
            issues.append(f"중복 링크 {target} · {n}개 (기존 {prior[target]}개)")
    return issues


def extra_navigation(before, after, actions):
    """Check even closed menus against the original screen and its actions at other widths."""
    if "links" not in before:
        return []
    known = {href for href, _ in before["links"]}
    known.update(k[5:] for a in actions for k in a["keys"] if k.startswith("href:"))
    extra = {href for href in after.get("nav_links", []) if href and not href.startswith("#")} - known
    if not extra:
        return []
    targets = ", ".join(sorted(extra)[:5])[:300]
    return [f"원본에 없는 메뉴 링크 {len(extra)}개 ({targets}) · 접힌 메뉴도 확인하고 빈 메뉴와 여는 버튼을 함께 제거하세요. "
            "현재 화면으로 가는 링크만 남으면 제목이나 로고로 옮겨 유지하고 불필요한 메뉴 바를 없애세요."]


def _control_keys(record):
    elements = record.get("elements", [])
    return ({k for keys, _ in elements for k in keys},
            {k for keys, visible in elements if visible for k in keys})


def missed(actions: list[dict], marks: dict[str, str], folded: list[dict], before: dict, after: dict,
           kept: set[str]) -> list[str]:
    """What `after`, one width's record, lost against `before`, the same width's as the screen was: a `keep`
    action gone, a `hide` one out of reach — hidden where it showed with no opener named, or folded behind one that
    does not bring it out — and a key that stays whatever the marks. A `hide` action already hidden in `before` and
    still in the page is as it was."""

    keys, shown = _control_keys(after)
    had, was = _control_keys(before)
    out = []
    for a in actions:
        own, mark = action_keys(a, actions), marks[str(a["id"])]
        if moved := moved_keys(a):
            if not moved <= shown:
                out.append(f"옮긴 일 「{a['do']}」 이(가) 새 위치에 보이지 않는다")
            continue
        if not own & had:
            continue
        if mark == "keep" and not own & keys:
            out.append(f"남길 일 「{a['do']}」 이(가) 페이지에 없다")
        elif mark == "keep" and own & was and not own & shown:
            out.append(f"남길 일 「{a['do']}」 이(가) 보이지 않는다")
        elif mark == "hide" and not own & shown and (openers := [f["opener"] for f in folded if f["action"] == a["id"]]):
            if not any(own.intersection((after.get("reached") or {}).get(key) or ()) for key in openers):
                out.append(f"접은 일 「{a['do']}」 이(가) `{', '.join(openers)}` 를 눌러도 나오지 않는다")
        elif mark == "hide" and not own & shown and (own & was or not own & keys):
            out.append(f"숨겨도 되는 일 「{a['do']}」 에 닿을 수 없다 — 접었다면 여는 컨트롤을 `folded` 에 적는다")
    out += [f"`{k}` 이(가) 사라졌다 (표시와 상관없이 남는다)" for k in sorted(kept - keys)]
    return out
