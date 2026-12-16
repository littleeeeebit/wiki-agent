"""Compare rendered mockups and carry the approved shared styles into adoption."""

import json
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

FINGERPRINT_JS = r"""() => {
  const root = getComputedStyle(document.documentElement), b = getComputedStyle(document.body)
  const visible = (selector, match = () => true) => Array.from(document.querySelectorAll(selector)).find(el => {
    const r = el.getBoundingClientRect()
    return r.width && r.height && r.right > 0 && r.left < innerWidth && getComputedStyle(el).visibility === 'visible' && match(r)
  })
  const heading = visible('h1,h2')
  const radius = selector => {
    const el = visible(selector)
    return el ? parseFloat(getComputedStyle(el).borderRadius) : null
  }
  const explicitHeader = visible('[data-ui-shell="header"]')
  const explicitNav = visible('[data-ui-shell="nav"]')
  const header = explicitHeader || visible('header')
  const bottom = visible('[data-ui-shell="bottom-nav"]') || (innerWidth < 768 && !explicitNav && !explicitHeader
    ? visible('nav,[role="navigation"]', r => r.top > innerHeight * .65 && r.top < innerHeight) : null)
  const nav = bottom || explicitNav || explicitHeader || visible('nav,aside,[role="navigation"]') || header
  const rect = nav?.getBoundingClientRect()
  const layout = !rect ? 'none' : bottom ? 'bottom-bar'
    : rect.width < innerWidth * .45 && rect.height > innerHeight * .45 ? 'left-sidebar' : 'top-bar'
  const items = nav ? Array.from(nav.querySelectorAll('a,button,[role="tab"],[role="menuitem"]'))
    .filter(el => el.getClientRects().length).map(el => (el.innerText || el.ariaLabel || '').trim().replace(/\s+/g,' ').toLowerCase()).filter(Boolean) : []
  return {
    has_token_block: !!document.querySelector('style#ui-design-tokens'),
    has_shell_block: !!document.querySelector('style#ui-shell-styles'),
    tokens: Object.fromEntries(Array.from(root).filter(k => k.startsWith('--ui-')).map(k => [k,root.getPropertyValue(k).trim()])),
    body: {bg:b.backgroundColor, color:b.color, font:b.fontFamily, font_size:b.fontSize},
    heading: heading && {font:getComputedStyle(heading).fontFamily, weight:getComputedStyle(heading).fontWeight},
    button_radius: radius('button,[role="button"]'), card_radius: radius('.card,.panel,article,[class*="card"],[class*="panel"]'),
    shell: {nav_layout: layout, has_header: !!header, has_bottom_nav: layout === 'bottom-bar', nav_items:items}
  }
}"""


def fingerprint(page, html: str) -> dict:
    return page.evaluate(FINGERPRINT_JS)


class _Contract(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.html = html
        self.offsets = [0, *(m.end() for m in re.finditer("\n", html))]
        self.opened = {}
        self.parts = {}
        self.feed(html)

    def position(self):
        line, col = self.getpos()
        return self.offsets[line - 1] + col

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        key = attrs.get("id") if tag == "style" else None
        if key not in ("ui-design-tokens", "ui-shell-styles"):
            marker = attrs.get("data-ui-shell")
            if marker == "main":
                self.parts.setdefault("main", self.get_starttag_text())
            key = marker if marker in ("nav", "header", "bottom-nav") else None
            if not key and tag in ("header", "nav", "aside"):
                key = "legacy-" + tag
        self.opened.setdefault(tag, []).append((key, self.position()))

    def handle_endtag(self, tag):
        if self.opened.get(tag):
            key, start = self.opened[tag].pop()
            if key:
                self.parts.setdefault(key, self.html[start:self.html.find(">", self.position()) + 1])


def extract_system_contract(html: str) -> dict:
    parts = _Contract(html).parts
    tokens = parts.pop("ui-design-tokens", "")
    styles = parts.pop("ui-shell-styles", "")
    shell = {k: v for k, v in parts.items() if not k.startswith("legacy-")}
    if not shell.keys() - {"main"}:
        shell = parts
    return {"tokens": tokens, "shell_styles": styles, "shell": shell,
            "summary": {"has_token_block": bool(tokens), "has_shell_block": bool(styles), "landmarks": list(shell)}}


def _family(style):
    return (style or {}).get("font", "").split(",")[0].strip(" '\"").casefold()


def _different(a, b):
    if not a or not b or a == b:
        return False
    colors = [list(map(float, re.findall(r"[\d.]+", value))) for value in (a, b)]
    return len(colors[0]) != len(colors[1]) or not colors[0] or any(
        abs(x - y) > (4 if i < 3 else .02) for i, (x, y) in enumerate(zip(*colors)))


def _original_nav(screen, width, folder):
    shot = screen.get("shots", {}).get(str(width))
    if not shot:
        return None
    try:
        boxes = Path(shot).with_suffix(".boxes.json").resolve()
        if not boxes.is_relative_to(folder):
            return None
        rows = json.loads(boxes.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, list) and len(row) >= 7 and row[5] == "nav":
            text = row[6]
            if isinstance(row[4], str) and isinstance(text, str) and len(text) < 120:
                return row[4], frozenset(text.lower().splitlines())
            break
    return None


def navigation_modes(screens, anchor, folder):
    """Only separate repeated, disjoint menus measured at the same original landmark."""
    regular = [s for s in screens if not s.get("size")]
    if not folder or len(regular) < 3:
        return {}
    modes = {}
    folder = folder.resolve()
    for width in (1920, 375):
        menus = {s["name"]: _original_nav(s, width, folder) for s in regular}
        if not menus.get(anchor):
            continue
        selector, labels = menus[anchor]
        counts = Counter(menus.values())
        for name, menu in menus.items():
            if menu and counts[menu] > 1 and menu[0] == selector and labels and menu[1] and labels.isdisjoint(menu[1]):
                modes.setdefault(name, {})[width] = menu[1]
    return modes


def _mode_menus(modes, at):
    # Prefer the rendered peer closest to the original destinations at this width.
    best = {}
    for name, widths in modes.items():
        for width, labels in widths.items():
            shell = at(name, width).get("shell")
            if shell:
                key = width, labels
                delta = len(labels ^ set(shell.get("nav_items", [])))
                if key not in best or delta < best[key][0]:
                    best[key] = delta, shell
    return {(name, width): best[width, labels][1] for name, widths in modes.items()
            for width, labels in widths.items() if (width, labels) in best}


def audit(screens: list[dict], views: dict[str, dict], anchor_screen: str | None = None,
          reference_view: dict | None = None, *, folder: Path | None = None) -> dict:
    regular = [s["name"] for s in screens if not s.get("size")]
    fixed = [s["name"] for s in screens if s.get("size")]
    anchor = anchor_screen or next(iter(regular + fixed), "")
    shell_anchor = anchor if anchor in regular else next(iter(regular), "")
    issues = []

    def at(name, width):
        return views.get(name, {}).get("fingerprint", {}).get(str(width), {})

    def reference(name, width):
        if reference_view is not None and name == anchor:
            return reference_view["fingerprint"][str(width)]
        return at(name, width)

    def issue(kind, left, right, severity="critical"):
        issues.append(dict(screen=name, width=width, severity=severity, kind=kind, detail=f"{left} → {right}"))

    menus = _mode_menus(navigation_modes(screens, shell_anchor, folder), at)
    for name in regular + fixed:
        width = 1920
        a, b = reference(anchor, width), at(name, width)
        if (name != anchor or reference_view is not None) and a and b:
            x, y = a["body"], b["body"]
            bg = _different(x.get("bg"), y.get("bg"))
            font = _family(x) != _family(y)
            if bg:
                issue("background", y["bg"], x["bg"])
            if font:
                issue("font", _family(y), _family(x))
            keys = ("--ui-bg", "--ui-surface", "--ui-ink", "--ui-accent", "--ui-font-sans")
            ta, tb = a.get("tokens", {}), b.get("tokens", {})
            changed = [k for k in keys if (k in ta) != (k in tb)
                       or k in ta and ta[k].strip().casefold() != tb[k].strip().casefold()]
            if changed or (a.get("has_token_block") != b.get("has_token_block") and
                           (font or bg or _different(x.get("color"), y.get("color")))):
                issue("tokens", ", ".join(changed) or "#ui-design-tokens", anchor)
            if name in regular and anchor in regular:
                for key in ("button_radius", "card_radius"):
                    if a.get(key) is not None and b.get(key) is not None and abs(a[key] - b[key]) > 6:
                        issue("radius", f"{key} {b[key]}", a[key], "warning")
                if not font and a.get("heading") and b.get("heading") and _family(a["heading"]) != _family(b["heading"]):
                    issue("heading_font", _family(b["heading"]), _family(a["heading"]), "warning")
        if name not in regular or (name == shell_anchor and reference_view is None):
            continue
        for width in (1920, 375):
            left, right = reference(shell_anchor, width).get("shell"), at(name, width).get("shell")
            if left and right:
                key = "nav_layout"
                if width == 375 and left.get(key) == right.get(key):
                    key = "has_bottom_nav"
                if left.get(key) != right.get(key):
                    issue("shell", f"{key} {right.get(key)}", left.get(key))
                left = menus.get((name, width), left)
                expected, actual = (sorted(set(s.get("nav_items", []))) for s in (left, right))
                if expected != actual:
                    issue("nav_items", actual, expected, "warning")
    critical = sum(i["severity"] == "critical" for i in issues)
    return dict(ok=not issues, critical_count=critical, warning_count=len(issues) - critical, anchor=anchor,
                checked_screens=regular + fixed, skipped_fixed=fixed, issues=issues)
