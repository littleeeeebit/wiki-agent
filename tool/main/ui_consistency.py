"""Compare rendered mockups and carry the approved shared styles into adoption."""

import json
import re
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path


def shared_shell(screen):
    return (not screen.get("size") or bool(screen.get("oneshot_kind"))) and screen.get("surface", "app") == "app"


def surface_rule(screen):
    rule = {
        "passive": "Passive display. Preserve transparency, placement and content. No controls, panels or app navigation.",
        "standalone": "Standalone view. Keep its task controls and return path. No shared app navigation.",
    }.get(screen.get("surface"), "Keep the original scope of navigation.")
    if base := screen.get("state_of"):
        rule += (f" State of {base}. Reuse its layout, typography, data, landmarks and controls in place. "
                 "Change only what this state needs.")
    return rule


def _has_shared_menu(screens):
    links = Counter(k for s in screens for k in {
        key for a in (s.get("composition") or {}).get("actions") or [] for key in a.get("keys", [])
        if key.startswith("href:") and not key.startswith("href:#")})
    return sum(count > 1 for count in links.values()) >= 2


def screen_roles(screens):
    """Use the recorded roles. For older captures infer only from the original controls, in capture order."""
    has_menu = _has_shared_menu(screens)
    bases = {}
    for screen in screens:
        actions = (screen.get("composition") or {}).get("actions")
        if screen.get("surface") or screen.get("size") or actions is None:
            yield screen
            continue
        counts = screen.get("kept", {})
        if has_menu and counts.get("links") == 0:
            passive = not actions and counts.get("buttons") == counts.get("fields") == 0
            yield dict(screen, surface="passive" if passive else "standalone")
            continue
        features = {k for a in actions for k in a.get("keys", []) if k.startswith(("feature:", "testid:"))}
        path = screen.get("path")
        if path and features and not screen.get("state_of"):
            name, keys = bases.setdefault(path, (screen["name"], features))
            if name != screen["name"] and screen.get("ready") and features & keys:
                screen = dict(screen, state_of=name)
        yield screen


FINGERPRINT_JS = r"""() => {
  const root = getComputedStyle(document.documentElement), b = getComputedStyle(document.body)
  const visible = (selector, match = () => true) => Array.from(document.querySelectorAll(selector)).find(el => {
    const r = el.getBoundingClientRect()
    return r.width > 1 && r.height > 1 && r.right > 0 && r.left < innerWidth &&
      el.checkVisibility({opacityProperty:true, visibilityProperty:true}) && match(r)
  })
  const heading = visible('h1') || visible('h2')
  const type = s => ({font:s.fontFamily, font_size:s.fontSize, weight:s.fontWeight, line_height:s.lineHeight})
  const parts = new Map()
  for (const el of document.querySelectorAll('[data-ui-part],input[type=search],[role=searchbox]')) {
    const r = el.getBoundingClientRect()
    if (!r.width || !r.height || !el.checkVisibility({opacityProperty:true,visibilityProperty:true})) continue
    const key = el.dataset.uiPart || 'search'
    const flows = el.childElementCount && !el.matches('button,a,input,select,textarea,[role=button],[role=searchbox]') &&
      el.computedStyleMap?.().get('height')?.value === 'auto'
    parts.set(key, parts.has(key) ? null : {
      ...(flows ? {content: [el.childElementCount, (el.innerText || '').length]} : {}),
      rect:[r.x,r.y,r.width,r.height].map(Math.round), ...type(getComputedStyle(el))})
  }
  const radius = selector => {
    const el = visible(selector)
    return el ? parseFloat(getComputedStyle(el).borderRadius) : null
  }
  const explicitHeader = visible('[data-ui-shell="header"]')
  const explicitNav = visible('[data-ui-shell="nav"]')
  const header = explicitHeader || visible('header')
  const nav = visible('[data-ui-shell="bottom-nav"]') || explicitNav || explicitHeader ||
    (innerWidth < 768 && visible('nav,[role="navigation"]', r => r.top > innerHeight * .65 && r.top < innerHeight)) ||
    visible('nav,aside,[role="navigation"]') || header
  const rect = nav?.getBoundingClientRect()
  const items = nav ? Array.from(nav.querySelectorAll('a,button,[role="tab"],[role="menuitem"]'))
    .filter(el => el.checkVisibility({opacityProperty:true,visibilityProperty:true}))
    .map(el => (el.innerText || el.ariaLabel || '').trim().replace(/\s+/g,' ').toLowerCase()).filter(Boolean) : []
  return {
    has_token_block: !!document.querySelector('style#ui-design-tokens'),
    has_shell_block: !!document.querySelector('style#ui-shell-styles'),
    tokens: Object.fromEntries(Array.from(root).filter(k => k.startsWith('--ui-')).map(k => [k,root.getPropertyValue(k).trim()])),
    body: {bg:b.backgroundColor, color:b.color, ...type(b)},
    heading: heading && type(getComputedStyle(heading)),
    parts: Object.fromEntries([...parts].filter(([,v]) => v)),
    button_radius: radius('button,[role="button"]'), card_radius: radius('.card,.panel,article,[class*="card"],[class*="panel"]'),
    viewport: [innerWidth, innerHeight],
    shell: {nav_rect: rect ? [rect.x, rect.y, rect.width, rect.height] : null, has_header: !!header, nav_items:items}
  }
}"""


def _navigation(shell, rect, viewport):
    # A single landmark can sit at the top on desktop and dock at the bottom on phones.
    layout = "none"
    if rect:
        _, y, w, h = rect
        width, height = viewport
        layout = ("bottom-bar" if height * .65 < y < height else
                  "left-sidebar" if w < width * .45 and h > height * .45 else "top-bar")
    return dict(shell, nav_rect=rect, nav_layout=layout, has_bottom_nav=layout == "bottom-bar")


def fingerprint(page, html: str) -> dict:
    result = page.evaluate(FINGERPRINT_JS)
    result["shell"] = _navigation(result["shell"], result["shell"]["nav_rect"], result.pop("viewport"))
    return result


def fingerprints(screen, view):
    """Older captures trusted the bottom-nav marker. Use the same render's boxes when unambiguous."""
    from . import ui_actions, ui_improve

    result = dict(view.get("fingerprint") or {})
    for width, fp in result.items():
        shell = fp.get("shell") or {}
        shot = view.get("shots", {}).get(width)
        if shot and shell.get("has_bottom_nav") and "nav_rect" not in shell:
            rects = [r[:4] for r in ui_actions.box_rows(Path(shot))
                     if ui_actions.box_attributes(r).get("data-ui-shell") == "bottom-nav"]
            if len(rects) == 1:
                result[width] = dict(fp, shell=_navigation(shell, rects[0], ui_improve.viewport(screen, int(width))))
    return result


class _Contract(HTMLParser):
    def __init__(self, html, *, track=None, inner=False):
        super().__init__()
        self.html = html
        self.offsets = [0, *(m.end() for m in re.finditer("\n", html))]
        self.opened = {}
        self.parts = {}
        self.features = Counter()
        self.track = track
        self.inner = inner
        self.spans = {}
        self.feed(html)

    def position(self):
        line, col = self.getpos()
        return self.offsets[line - 1] + col

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if feature := attrs.get("data-feature"):
            self.features[feature] += 1
        key = attrs.get("id") if tag == "style" else None
        if key not in ("ui-design-tokens", "ui-shell-styles"):
            marker = attrs.get("data-ui-shell")
            if marker == "main":
                self.parts.setdefault("main", self.get_starttag_text())
            key = marker if marker in ("nav", "header", "bottom-nav") else None
            if not key and tag in ("header", "nav", "aside"):
                key = "legacy-" + tag
        start = self.position()
        content = start + len(self.get_starttag_text()) if tag == self.track else None
        if content is not None and not self.inner:
            self.spans[start] = content
        self.opened.setdefault(tag, []).append((key, start, content))

    def handle_endtag(self, tag):
        if self.opened.get(tag):
            key, start, content = self.opened[tag].pop()
            if tag == self.track:
                if self.inner:
                    self.spans[content] = self.position()
                else:
                    self.spans[start] = self.html.find(">", self.position()) + 1
            if key:
                self.parts.setdefault(key, self.html[start:self.html.find(">", self.position()) + 1])


def feature_counts(html):
    return _Contract(html).features


def element_sources(html, tag, limit, *, inner=False):
    """Use source offsets, not outerHTML, which rewrites quotes, whitespace and SVG."""
    spans = _Contract(html, track=tag, inner=inner).spans
    return [html[start:end] for start, end in spans.items() if 0 < end - start <= limit]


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
    regular = [s for s in screens if shared_shell(s)]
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


def part_changes(expected, actual):
    for part in sorted(expected.keys() & actual.keys()):
        left, right = expected[part], actual[part]
        # An auto-height region may grow with its rows. Its origin, width and type still have to match.
        reflow = "content" in left and "content" in right and left["content"] != right["content"]
        size = 3 if reflow else 4
        if any(abs(x - y) > 8 for x, y in zip(left["rect"][:size], right["rect"][:size])):
            yield part, "state_layout", right["rect"], left["rect"]
        for key in ("font_size", "weight", "line_height"):
            if left.get(key) != right.get(key):
                yield part, "state_type", f"{key} {right.get(key)}", left.get(key)


def _compare_states(screens, views, anchor, at, issues):
    for screen in screens:
        name, base = screen["name"], screen.get("state_of")
        if not base or base not in views:
            continue
        if name == anchor:
            name, base = base, name
        view = views.get(name, {})
        same_pair = view.get("reviewed_parent") and view["reviewed_parent"] == views.get(base, {}).get("reviewed")
        for width in ((1920,) if screen.get("size") else (1920, 375)):
            expected, actual = (at(n, width).get("parts", {}) for n in (base, name))
            review = view.get("visual", {}).get(str(width), {})
            # A moved control needs an explicit reason from the paired review of these exact renders.
            for part, kind, value, ref in part_changes(expected, actual):
                reason = review.get("role_changes", {}).get(part) if same_pair else None
                detail = f"{part} {value} → {base} {ref}"
                issues.append(dict(screen=name, width=width, kind=kind, severity="warning" if reason else "critical",
                                   detail=f"{detail} · {reason}" if reason else detail))


def _compare_shell(reference, rendered, width, menu, issue):
    for role in ("body", "heading"):
        a = reference.get(role) or {}
        b = rendered.get(role) or {}
        changed = [k for k in ("font_size", "weight", "line_height") if k in a and k in b and a[k] != b[k]]
        if changed:
            issue("typography", role + " " + ", ".join(f"{k} {b[k]}" for k in changed),
                  ", ".join(a[k] for k in changed), "warning")
    left, right = reference.get("shell"), rendered.get("shell")
    if left and right:
        key = "nav_layout"
        if width == 375 and left.get(key) == right.get(key):
            key = "has_bottom_nav"
        if left.get(key) != right.get(key):
            issue("shell", f"{key} {right.get(key)}", left.get(key))
        left = menu or left
        expected, actual = (s.get("nav_items", []) for s in (left, right))
        if expected != actual:
            issue("nav_items", actual, expected, "warning")


def _compare_tokens(a, b, anchor, issue, *, complete=False):
    ta, tb = a.get("tokens", {}), b.get("tokens", {})
    keys = sorted(ta.keys() | tb.keys()) if complete else (
        "--ui-bg", "--ui-surface", "--ui-ink", "--ui-accent", "--ui-font-sans")
    changed = [k for k in keys if (k in ta) != (k in tb)
               or k in ta and ta[k].strip().casefold() != tb[k].strip().casefold()]
    if changed or (a.get("has_token_block") is True and b.get("has_token_block") is False):
        issue("tokens", ", ".join(changed) or "#ui-design-tokens", anchor)


def audit(screens: list[dict], views: dict[str, dict], anchor_screen: str | None = None,
          reference_view: dict | None = None, *, folder: Path | None = None) -> dict:
    by_name = {s["name"]: s for s in screens}
    regular = [s["name"] for s in screens if shared_shell(s)]
    fixed = [s["name"] for s in screens if s.get("size") and s.get("surface", "app") == "app" and not shared_shell(s)]
    independent = [s["name"] for s in screens if s.get("surface", "app") != "app"]
    checked = regular + fixed + independent
    anchor = anchor_screen or next(iter(checked), "")
    issues = []
    measured = {name: fingerprints(by_name.get(name, {}), view) for name, view in views.items()}
    if reference_view is not None:
        original = fingerprints(by_name.get(anchor, {}), reference_view)

    def at(name, width):
        return measured.get(name, {}).get(str(width), {})

    def reference(name, width):
        if reference_view is not None and name == anchor:
            return original.get(str(width), {})
        return at(name, width)

    def issue(kind, left, right, severity="critical"):
        issues.append(dict(screen=name, width=width, severity=severity, kind=kind, detail=f"{left} → {right}"))

    _compare_states(screens, views, anchor, at, issues)
    groups = {}
    for name in regular:
        groups.setdefault(by_name[name].get("kind", ""), []).append(by_name[name])
    width = 1920  # Fixed-size captures also store their fingerprint here.
    a = reference(anchor, width)
    for name in checked:
        b = at(name, width)
        if (name == anchor and reference_view is None) or not a or not b:
            continue
        native_run = bool(by_name[name].get("oneshot_kind"))
        _compare_tokens(a, b, anchor, issue, complete=native_run)
        # Original passive surfaces can be transparent. OneShot designs share their base colours throughout.
        if not native_run and (name in independent or anchor in independent):
            continue
        x, y = a.get("body", {}), b.get("body", {})
        if _different(x.get("bg"), y.get("bg")):
            issue("background", y["bg"], x["bg"])
        if _family(x) != _family(y):
            issue("font", _family(y), _family(x))

    for group in groups.values():
        shell_anchor = anchor if by_name.get(anchor) in group else group[0]["name"]
        menus = _mode_menus(navigation_modes(group, shell_anchor, folder), at)
        for screen in group:
            name = screen["name"]
            if name == shell_anchor and (name != anchor or reference_view is None):
                continue
            for width in ((1920,) if screen.get("size") else (1920, 375)):
                a, b = reference(shell_anchor, width), at(name, width)
                _compare_shell(a, b, width, menus.get((name, width)), issue)
                for key in ("button_radius", "card_radius"):
                    if a.get(key) is not None and b.get(key) is not None and abs(a[key] - b[key]) > 6:
                        issue("radius", f"{key} {b[key]}", a[key], "warning")
                if a.get("heading") and b.get("heading") and _family(a["heading"]) != _family(b["heading"]):
                    issue("heading_font", _family(b["heading"]), _family(a["heading"]), "warning")
    critical = sum(i["severity"] == "critical" for i in issues)
    return dict(ok=not issues, critical_count=critical, warning_count=len(issues) - critical, anchor=anchor,
                checked_screens=checked, shell_screens=regular, skipped_fixed=fixed, issues=issues)
