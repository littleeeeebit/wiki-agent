"""Pure prompt, validation, and screen-mapping helpers for greenfield oneshot `[화면 개선]` runs.

Zero internal imports so both `ui_*` and `oneshot_*` modules can import this leaf without cycles.
"""

from __future__ import annotations

import json
import re

SCREEN_SCOPE = (
    "OneShot screen work: backend, API, schema and persistence changes needed by the approved screens "
    "are automatically authorized. Do not ask permission for them. Existing endpoints describe the starting "
    "implementation. Preserve existing clients, authorization, data and pinned tests.\n"
)
MOCK_SCOPE = (
    "The adopted mockups govern layout and behavior over earlier feature descriptions, screen purposes and "
    "completion summaries. Respect explicit owner exclusions and later instructions. Missing backend support "
    "never justifies dropping, disabling or making an approved interaction read-only.\n"
)

FREQ_WHERE = {
    "every": "첫 화면 바로 보임 (필요한 기능 · 늘 쓴다)",
    "sometimes": "한 번 클릭 · 드로어/탭 (숨겨도 되는 기능 · 가끔 쓴다)",
    "rarely": "설정 · 더 보기 (숨겨도 되는 기능 · 드물게 쓴다)",
}


def route_collides_api(route: str, api_ops: list[str]) -> bool:
    for op in api_ops:
        parts = op.split(None, 1)
        if len(parts) != 2:
            continue
        pattern = "^" + re.sub(r"\{[^}]+\}", "[^/]+", re.escape(parts[1]).replace(r"\{", "{").replace(r"\}", "}")) + "$"
        if re.fullmatch(pattern, route):
            return True
    return False


SURFACES = {"screen": "앱 화면", "overlay": "다른 앱 위", "notification": "알림"}
DESKTOP_SURFACES = {"window": "창", "dialog": "대화 상자", "floating": "다른 프로그램 위", "tray": "알림 영역"}
NATIVE = {"android": SURFACES, "desktop": DESKTOP_SURFACES}

CRAFT = (
    "Lead with the core task or open-ended input. Keep examples, presets and quick fills quiet and optional "
    "so newcomers never mistake them for the only choices. Give each intent one home, merging competing controls "
    "even when labels differ. Carry the brand title, shell, header rhythm and type across each platform's screens. "
    "Use warmth, alignment and intentional negative space to frame the task. Rebalance accidental voids. "
    "Declare elevation once with tone, shadow or hairline. Avoid nested cards, "
    "uniform 1dp/1px wireframe boxes and borders under soft shadows. Pair editorial titles with UI body sans "
    "using size + weight + muted opacity. Use supplied art or typeset real titles and creator/state on distinct "
    "covers and thumbnails. Never recycle generic clipart stamps. Draw domain icons and helpful empty states "
    "in inline SVG. Avoid emoji and blank placeholders. Use directional gradient shimmer for loading skeletons, "
    "never flat opacity blinking. Apply Apple/Emil motion with instant pointer-down scale 0.97, critically damped "
    "springs (damping=1.0, ~0.8 only for momentum swipes), interruptible velocity handoff on drags, reduced motion "
    "and deterministic settling for captures. Keep internal pipeline jargon "
    "(요청 라우팅, 후보 탐색, 근거 검증, 중계 경로) and raw module IDs out of consumer copy.\n"
)


def shot_widths(kind: str) -> tuple[int, ...]:
    return {"android": (375,), "desktop": (1920,), "webapp": (1920, 375)}[kind]


def _size(meta, kind):
    if kind == "android":
        return [390, 844]
    window = meta.get("window") or (meta.get("profile") or {}).get("window")
    match = re.fullmatch(r"([1-9]\d{0,4})\s*[x×]\s*([1-9]\d{0,4})", str(window).strip())
    return list(map(int, match.groups())) if match else [1280, 800]


def _goal(meta, kind):
    first = meta.get("first_screen", "")
    return first.get(kind, "") if isinstance(first, dict) else first


def _platform(meta, kind):
    if kind == "webapp":
        return "webapp, responsive 1920×1080 PC and 375×812 phone"
    w, h = _size(meta, kind)
    if kind == "android":
        return f"Android phone {w}×{h} ({meta.get('device') or 'phone'}), 48dp targets, bottom tabs in thumb reach"
    return f"Windows desktop window {w}×{h}, pointer hover affordances, structured workspace, no stretched phone"


def _overlay_forbidden(meta):
    return "android_permissions" in meta and not any(
        str(p).endswith("SYSTEM_ALERT_WINDOW") for p in meta.get("android_permissions") or [])


def _targets(meta):
    kinds = meta.get("kinds") or [meta["shape"]]
    lines = ["Use one shared #ui-design-tokens visual identity. Give each platform its own native shell and layout."]
    if meta["shape"] == "kinds":
        lines.append(f"Every screen MUST include a kind from {kinds}. Screen names are globally unique.")
    for kind in kinds:
        rule = 'unique "path" starting with /, primary at /, no API path collision'
        if kind == "android":
            rule = ('no path. Set "surface" to "screen" for all activity pages, tabs, in-app modals and in-app bottom sheets. '
                    'Use "notification" only for Android notification-shade panels. Use "overlay" only for floating layers '
                    'drawn over other apps or the launcher with approved SYSTEM_ALERT_WINDOW permission')
            if _overlay_forbidden(meta):
                rule += ". overlay is FORBIDDEN for this app — use screen for in-app sheets/dialogs"
        elif kind == "desktop":
            rule = ('no path. Set "surface" to "window" for the main application window (required for primary, '
                    'preferred for top-level views). Use "dialog" only for a separate modal child of the main window, '
                    'such as settings or confirmation. Use "floating" only for always-on-top windows over other programs '
                    'and "tray" only for notification-area tray menus or flyouts')
        lines.append(f"- {kind} ({_platform(meta, kind)}). First screen goal: {_goal(meta, kind)}. Use {rule}.")
    return "\n".join(lines)


def _fmt_features(items: list[dict]) -> str:
    lines = []
    for f in items:
        key = "endpoints" if f.get("endpoints") or not f.get("parts") else "parts"
        kinds = f" [kinds: {', '.join(f['kinds'])}]" if f.get("kinds") else ""
        lines.append(f"- `{f['id']}` ({f['name']}): {f['why']} [{key}: {', '.join(f.get(key) or [])}]{kinds}")
    return "\n".join(lines) or "- (none)"


ART_BRIEF = (
    "Before writing HTML, declare each concept's surface_mode (operate, read, persuade or experience). "
    "In protagonist_action, name the one core task or open-ended capability that leads visually and the "
    "examples, presets or filters that must stay quiet and subordinate. In aesthetic_thesis, state what "
    "makes the composition unmistakable even with the brand name covered. Prioritize Originality and "
    "Design Quality over generic defaults.\n\n"
)
ART_EXAMPLE = '"surface_mode": "operate", "protagonist_action": "...", "aesthetic_thesis": "...", '


def concept_text(meta: dict, *, concepts: int, limits: str, labelled: str, direct=False) -> str:
    """Identity and placement rules for greenfield apps."""

    features = meta.get("features") or []
    freq = meta.get("frequency") or {}
    grouped = {k: [f for f in features if freq.get(f["id"]) == k] for k in ("every", "sometimes", "rarely", "never")}
    debug = ("Place dev-debug only as rarely on a non-primary settings or advanced screen, never S1 or /. "
             "Its purpose or route must include 설정, 고급, settings or advanced.\n"
             if any(f["id"] == "dev-debug" for f in features) else "")
    profile = meta.get("profile") or {}
    ui_lang = profile.get("ui_language", "ko")
    responsive = profile.get("responsive", "desktop-mobile")
    lang_note = "natural Korean" if ui_lang == "ko" else "English" if ui_lang == "en" else "Korean/English as appropriate"
    api_lines = "\n".join(f"- `{op}`" for op in meta.get("api_ops") or []) or "- (none)"
    web = meta.get("shape", "webapp") == "webapp"
    target = "a brand-new web application" if web else "the requested platforms"
    layout = (f"- Responsive target: `{responsive}` (design both 1920×1080 PC and 375×812 phone layouts independently)."
              if web else _targets(meta))
    first = f"First screen goal (owner's words):\n{meta.get('first_screen', '')}\n\n" if web else ""
    primary = "the primary screen `/`" if web else "each applicable kind's primary screen"
    placement = (
        'Exactly one screen must have `"primary": true` and `"path": "/"`, and it must include every `every` feature. '
        "Every `every`, `sometimes`, and `rarely` feature must be assigned to at least one screen; no `never` feature may "
        "be assigned to any screen." if web else
        'For EACH kind provide exactly one "primary": true screen holding ALL applicable `every` features and ZERO '
        '`rarely` or `never` features. Place `sometimes` on primary or one tap/click away. Place every non-`never` '
        'feature in each kind it belongs to. Never place other kinds’ features or `never` features. '
        'Use unique names (1–60 characters) and a purpose (1–300 characters) per screen.'
    )
    layouts = ("State each concept's PC layout (1920×1080) and phone layout (375×812) independently." if web else
               "Describe each target layout independently. Use pc for wide layouts and phone for touch layouts.")
    sample = '"path": "/"'
    if not web:
        kind = (meta.get("kinds") or [meta["shape"]])[0]
        if kind in NATIVE:
            sample = f'"surface": "{next(iter(NATIVE[kind]))}"'
        if meta["shape"] == "kinds":
            sample = f'"kind": "{kind}", {sample}'
    return (
        f"You are designing the frontend **completely from scratch** (`depth: fresh`) for {target} "
        "whose backend API or core is already built and approved.\n\n"
        "CRITICAL — GREENFIELD FROM SCRATCH:\n"
        "- Any existing frontend files in this repository worktree are throwaway backend-measurement shells and will "
        "be DELETED completely before implementation. Do NOT inspect, copy, preserve, or imitate any existing "
        "frontend layout, components, or styles.\n"
        "- Design the screen architecture and visual system from first principles based solely on the product's "
        "purpose and the owner's feature frequency classification.\n"
        f"{SCREEN_SCOPE}"
        f"- UI language: `{ui_lang}` (write screen names, purposes, labels and visible UI copy in {lang_note}).\n"
        f"{layout}\n\n"
        f"Product summary:\n{meta.get('sentence', '')}\n\n"
        f"Confirmed intent:\n{json.dumps(meta.get('intent') or {}, ensure_ascii=False)}\n\n"
        f"{first}"
        "Owner's Feature Board (Stage 1 — MUST be obeyed strictly):\n\n"
        f"1. `every` (REQUIRED — MUST appear on {primary} immediately visible without clicking):\n{_fmt_features(grouped['every'])}\n\n"
        f"2. `sometimes` (MAY HIDE — one click away via tab, drawer, modal, or a secondary screen):\n{_fmt_features(grouped['sometimes'])}\n\n"
        f"3. `rarely` (MAY HIDE — settings/secondary screen or tucked behind secondary navigation):\n{_fmt_features(grouped['rarely'])}\n\n"
        f"{debug}"
        f"4. `never` (EXCLUDED — MUST NOT appear on any screen):\n{_fmt_features(grouped['never'])}\n\n"
        f"Served backend API operations (screen routes MUST NOT collide with these paths):\n{api_lines}\n\n"
        "First, decide the minimal, clean set of screens (`screens`, typically 1 to 4 screens). "
        f"{placement}\n\n"
        f"Then propose {concepts} genuinely distinct composition concepts for these screens designed together. "
        "Each is a different spatial answer to the product's purpose — what the screen leads with, how workspace regions "
        "are cut, what folds away behind a click — never two colourings or spacings of the same layout. "
        f"{layouts}\n\n"
        f"{ART_BRIEF}"
        "Before choosing concepts, infer the interaction archetype (such as dense triage or progressive studio). "
        "Design for the interaction, typography and visual craft. Give each direction a distinct visual signature "
        "on the actual work surface. Name the first visible action and its result at each target size.\n\n"
        "1. Craft-Native Evolution: perfect the native interaction with clear spatial hierarchy, controlled density and less noise.\n"
        "2. Cross-Domain Structural Transfer: find an unrelated field solving the same cognitive task. Borrow its spatial "
        "grammar, rhythm and hierarchy. Use distinct `analogy_domain` values.\n\n"
        "Anti-cliché: reject generic SaaS dashboard templates, card-in-card grids, and bland default styling.\n\n"
        f"{CRAFT}\n"
        + ("Use no tools or external references. Return an empty `references` list.\n\n" if direct else
           "Look for excellent public product tours, interactive demos, design systems, curated galleries or apps with WebFetch. "
           "Exclude login/consent walls and dated docs. Describe only the structure to borrow. References: 0 to 2 items "
           "(empty [] allowed when principle-driven).\n\n")
        + "End with a fenced block labelled `ui-concepts`:\n"
        "```ui-concepts\n"
        "{\n"
        '  "screens": [{"name": "<short screen name>", ' + sample + ', "purpose": "<one-line purpose>", "primary": true, "features": ["<feature_id>"]}],\n'
        '  "hold": "",\n'
        '  "label": "<plain summary line, <= 12 words>",\n'
        '  "concepts": [\n'
        '    {"name": "...", "label": "...", "line": "...", "pc": "...", "phone": "...", '
        '"interaction_archetype": "...", "analogy_domain": "...", "structural_transfer": "...", '
        f"{ART_EXAMPLE}"
        '"references": [{"url": "https://...", "take": "..."}]}\n'
        "  ]\n"
        "}\n"
        "```\n"
        f"{labelled}\nMaximum characters per string: {limits}. Keep well below the limits. Check both concepts before returning.\n"
    )


def _location(item, idx, kind, primary, seen_paths, api_ops, errors):
    if kind in NATIVE:
        surface = item.get("surface")
        if not isinstance(surface, str) or surface not in NATIVE[kind]:
            errors.append(f"`screens[{idx}].surface` 는 {kind}의 {', '.join(NATIVE[kind])} 중 하나다")
        if kind == "desktop" and primary and surface != "window":
            errors.append("PC 앱 첫 화면은 `window` 여야 한다")
        return {"surface": surface}
    path = str(item.get("path") or "").strip()
    if not path.startswith("/") or " " in path:
        errors.append(f"`screens[{idx}].path` 는 `/` 로 시작하는 경로다")
    elif path in seen_paths:
        errors.append(f"화면 경로 `{path}` 가 겹친다")
    elif route_collides_api(path, api_ops):
        errors.append(f"화면 경로 `{path}` 가 백엔드 API 경로와 겹친다")
    else:
        seen_paths.add(path)
    if primary and path != "/":
        errors.append(f"첫 화면(`primary: true`)의 경로는 `/` 여야 한다 (`{path}`)")
    return {"path": path}


def _check_screen_features(item: dict, idx: int, name: str, known_ids: set[str], freq: dict[str, str],
                           placed: set[str], errors: list[str]) -> list[str]:
    fids = item.get("features")
    if not isinstance(fids, list) or not all(isinstance(x, str) for x in fids):
        errors.append(f"`screens[{idx}].features` 는 기능 id 목록이다")
        return []
    clean = list(dict.fromkeys(fids))
    for fid in clean:
        if fid not in known_ids:
            errors.append(f"화면 `{name}` 에 없는 기능 id `{fid}` 가 있다")
        elif freq.get(fid) == "never":
            errors.append(f"화면에 없기로(`never`) 정한 기능 `{fid}` 이 화면 `{name}` 에 들어갔다")
        else:
            placed.add(fid)
    return clean


def _check_coverage(primaries: list[set[str]], features: list[dict], freq: dict[str, str],
                    placed: set[str], errors: list[str]) -> None:
    if len(primaries) != 1:
        errors.append("`primary: true` 인 첫 화면은 정확히 하나여야 한다")
    else:
        missing_every = [f["id"] for f in features if freq.get(f["id"]) == "every" and f["id"] not in primaries[0]]
        if missing_every:
            errors.append("늘 쓰는(`every`) 기능은 첫 화면에 모두 놓여야 한다: " + ", ".join(missing_every))
    missing_active = [f["id"] for f in features if freq.get(f["id"]) != "never" and f["id"] not in placed]
    if missing_active:
        errors.append("어느 화면에도 놓이지 않은 기능이 있다: " + ", ".join(missing_active))


def debug_screen(screens, frequency):
    placed = [s for s in screens if "dev-debug" in s["features"]]
    if frequency.get("dev-debug") != "rarely" or not placed or any(
            s["id"] == "S1" or s["primary"] or s["reached"] == "start" or not re.search(
                "설정|고급|settings|advanced", s["purpose"] + s.get("route", ""), re.I) for s in placed):
        raise ValueError("dev-debug는 첫 화면(S1)이 아닌 설정 / 고급 화면에 rarely로 배치하세요.")


def validate_screens(value, meta: dict) -> list[dict]:
    """Validate the greenfield `screens` array against the owner's Feature Board and API paths."""

    if not isinstance(value, dict):
        raise ValueError("`ui-concepts` 는 객체다")
    raw_screens = value.get("screens")
    if not isinstance(raw_screens, list) or not raw_screens:
        raise ValueError("`screens` 는 하나 이상의 화면 목록이어야 한다")
    features = meta.get("features") or []
    freq = meta.get("frequency") or {}
    target = meta.get("shape", "webapp")
    kinds = meta["kinds"] if target == "kinds" else [target]
    grouped = {k: [f for f in features if target == "webapp" or k in f.get("kinds", [k])] for k in kinds}
    errors: list[str] = []
    parsed: list[dict] = []
    seen_names: set[str] = set()
    seen_paths: set[str] = set()
    placed = {k: set() for k in kinds}
    for idx, item in enumerate(raw_screens, 1):
        if not isinstance(item, dict):
            errors.append(f"`screens[{idx}]` 는 객체다")
            continue
        kind = item.get("kind") if target == "kinds" else target
        if kind not in kinds:
            errors.append(f"`screens[{idx}].kind` 는 {kinds} 중 하나다")
            continue
        name = str(item.get("name") or "").strip()
        purpose = str(item.get("purpose") or "").strip()
        if not name or len(name) > 60 or (target != "webapp" and not isinstance(item["name"], str)):
            errors.append(f"`screens[{idx}].name` 은 60자 이하의 비지 않은 이름이다")
        elif name in seen_names:
            errors.append(f"화면 이름 `{name}` 이 겹친다")
        seen_names.add(name)
        if not purpose or len(purpose) > 300 or (target != "webapp" and not isinstance(item["purpose"], str)):
            errors.append(f"`screens[{idx}].purpose` 는 300자 이하의 비지 않은 글이다")
        ids = {f["id"] for f in grouped[kind]}
        fids = _check_screen_features(item, idx, name, ids, freq, placed[kind], errors)
        if target != "webapp" and not isinstance(item.get("primary", False), bool):
            errors.append(f"`screens[{idx}].primary` 는 true 또는 false다")
        primary = bool(item.get("primary"))
        if target != "webapp" and primary and any(freq.get(fid) == "rarely" for fid in fids):
            errors.append(f"{kind} 첫 화면에는 `rarely` 기능을 놓을 수 없다: {name}")
        if kind == "android" and item.get("surface") == "overlay" and _overlay_forbidden(meta):
            errors.append("Android `overlay` 는 다른 앱 위에 그리는 권한(`SYSTEM_ALERT_WINDOW`)이 있는 앱에만 쓸 수 있다 — "
                          "앱 안의 시트·대화상자는 `screen` 을 써라")
        location = _location(item, idx, kind, primary, seen_paths, meta.get("api_ops") or [], errors)
        screen = dict(name=name, purpose=purpose, primary=primary, features=fids, **location)
        if target == "kinds":
            screen["kind"] = kind
        parsed.append(screen)
    for kind, own in grouped.items():
        group = [dict(s, id=f"S{i}", route=s.get("path", ""),
                      reached="start" if s["primary"] or s.get("path") == "/" else "one-click")
                 for i, s in enumerate(parsed, 1) if s.get("kind", target) == kind]
        problems = []
        _check_coverage([set(s["features"]) for s in group if s["primary"]], own, freq, placed[kind], problems)
        errors.extend(f"{kind}: {problem}" for problem in problems)
        if not errors and any(f["id"] == "dev-debug" for f in own):
            debug_screen(group, freq)
    if errors:
        raise ValueError("\n".join(errors))
    return parsed


def build_screens_and_marks(parsed_screens: list[dict], meta: dict) -> tuple[list[dict], dict[str, str], dict[str, str]]:
    """Build `ui_improve` screen objects, `marks` (`keep`/`hide`), and `mark_reasons` from the board + screen map."""

    by_id = {f["id"]: f for f in meta.get("features") or []}
    freq = meta.get("frequency") or {}
    out_screens: list[dict] = []
    marks: dict[str, str] = {}
    reasons: dict[str, str] = {}
    aid = 1
    target = meta.get("shape", "webapp")
    paths = {s["path"] for s in parsed_screens if "path" in s}
    for idx, screen in enumerate(parsed_screens, 1):
        actions = []
        for fid in screen["features"]:
            feat = by_id[fid]
            cls = freq.get(fid, "every")
            actions.append({
                "id": aid,
                "feature_id": fid,
                "frequency": cls,
                "do": f"{feat['name']} — {feat['why']}"[:80],
                "keys": [f"feature:{fid}"],
                "where": FREQ_WHERE.get(cls, ""),
            })
            marks[str(aid)] = "keep" if cls == "every" else "hide"
            if cls != "every" and feat.get("why"):
                reasons[str(aid)] = feat["why"][:100]
            aid += 1
        kind = screen.get("kind", target)
        location = {}
        if target != "webapp":
            location = {"kind": kind, "oneshot_kind": kind}
        if kind in NATIVE:
            surface = screen["surface"]
            path = f"/{kind}/s{idx}"
            while path in paths:
                path += "-mock"
            location.update(path=path, native_surface=surface, size=_size(meta, kind),
                            surface="app" if surface in ("screen", "window") else "standalone")
        else:
            location["path"] = screen["path"]
        out_screens.append({
            "name": screen["name"],
            **location,
            "primary": screen["primary"],
            "features": list(screen["features"]),
            "shots": {},
            "findings": [],
            "kept": {},
            "composition": {
                "wrong": True,
                "label": screen["purpose"],
                "why": "백엔드 실측 껍데기를 걷어내고 백지에서 새로 설계하는 화면이다.",
                "actions": actions,
            },
        })
    return out_screens, marks, reasons


def _feature_line(feat: dict, cls: str) -> str:
    endpoints = feat.get("endpoints") or []
    suffix = f" [API: {', '.join(endpoints)}]" if endpoints else ""
    if not endpoints and feat.get("parts"):
        suffix = f" [parts: {', '.join(feat['parts'])}]"
    return f"- `data-feature=\"{feat['id']}\"` ({feat['name']}, class `{cls}`): {feat['why']}{suffix}"


def studio_context(meta: dict, screen: dict) -> str:
    """Extra greenfield instructions for mockup builders (`ui_mockup_studio` and `revise_text`)."""

    by_id = {f["id"]: f for f in meta.get("features") or []}
    freq = meta.get("frequency") or {}
    ui_lang = (meta.get("profile") or {}).get("ui_language", "ko")
    lang_note = "natural Korean" if ui_lang == "ko" else "English" if ui_lang == "en" else ui_lang
    actions = (screen.get("composition") or {}).get("actions") or []
    fids = screen.get("features") or [a["feature_id"] for a in actions if a.get("feature_id")]
    active = "\n".join(_feature_line(by_id[fid], freq.get(fid, "every")) for fid in fids if fid in by_id) or "- (none)"
    excluded = ", ".join(f"`{f['id']}` ({f['name']})" for f in meta.get("features") or []
                         if freq.get(f["id"]) == "never") or "(none)"
    kind = screen.get("oneshot_kind", meta.get("shape", "webapp"))
    platform = _platform(meta, kind)
    if kind in NATIVE:
        platform += f", native_surface={screen['native_surface']}"
    return (
        "GREENFIELD ONESHOT DESIGN (FROM SCRATCH):\n"
        f"{SCREEN_SCOPE}"
        "- Do NOT inspect, imitate, or preserve any existing frontend files in the repository worktree — they are "
        "throwaway backend-measurement shells that will be completely deleted before implementation.\n"
        f"- Write all visible UI text in {lang_note}.\n"
        f"- Product: {meta.get('sentence', '')}\n"
        f"- Target: {platform}.\n"
        f"- First screen goal: {_goal(meta, kind)}\n"
        f"{CRAFT}"
        "- Map features to the work they enable. A capability may live on a field, row, "
        "selection or disclosure. Avoid a dashboard of equally prominent feature buttons. "
        "Put the next action where the visitor completes its prerequisites. Give the work "
        "itself the most space. Show a single entry for each operation on the same object. "
        "Use data-ui-item on repeated records with their own contextual actions.\n"
        "- Every feature assigned to this screen MUST have a visible/reachable interactive control carrying "
        "`data-feature=\"<feature_id>\"` matching its exact id below:\n"
        f"{active}\n"
        f"- Features marked `never` (MUST NOT appear anywhere on the screen): {excluded}\n"
    )


def _native_port(kinds):
    rules = [
        "### Step 1 — Remove previous UI screens, stubs and obsolete themes",
        "Strip throwaway UI and replaced layouts cleanly. Keep core modules, pinned contract tests, user data, "
        "Gradle and other build configs, app entrypoints and system integrations intact.",
        "### Step 2 — Port the approved HTML mockups faithfully into native components",
        "Read `docs/design/screens.md` and `docs/design/design-system.json`. Map #ui-design-tokens into the "
        "theme and use kind_contracts for each platform's own shell. Preserve every interaction on its approved "
        "surface or route. Treat shot suffixes as reference names.",
        "- " + CRAFT.rstrip(),
        "- Port inline SVG icons, brand motifs and empty-state illustrations to ImageVector, Compose Canvas, "
        "VectorDrawable or native SVG. Keep their shape and proportions. Avoid bracket stand-ins.",
        "- In Compose use AnimatedContent with directional slide and fade plus SizeTransform, animateContentSize "
        "for disclosures and animateFloatAsState for 100–160ms press feedback. "
        "Give pointer users hover elevation via MutableInteractionSource or platform equivalents.",
        "- Match loading skeletons to the real layout. Animate step progress from real work. "
        "Avoid robotic linear tweens and abrupt state pops. Ensure UI Automator "
        "and screenshot states settle deterministically, including loading, without endless blocking animation.",
        "- Keep every feature:<id> tag and accessible name. Verify AA contrast (4.5:1 normal text, 3:1 large text "
        "and controls) and pass instrumented scenarios and UIA checks. Exercise each first task with real data.",
    ]
    if "android" in kinds:
        rules.append("- Use real dp/sp and WindowInsets.safeDrawing or navigationBarsPadding(). Verify 48dp targets "
                     "and unclipped footers on 450dpi+ physical phones including Galaxy S21+ with 3-button navigation.")
    if "desktop" in kinds:
        rules.append("- Use Windows DPI-aware logical sizing. Test pointer and keyboard access, resizing, text "
                     "scaling, window insets and footer visibility.")
    if "webapp" in kinds:
        rules.append("- Port web routes to responsive components, retaining both approved layouts and SVG artwork.")
    return "\n".join(rules) + "\n"


def art_section(concept: dict) -> str:
    labels = {"surface_mode": "화면 모드", "protagonist_action": "핵심 과업과 보조 요소", "aesthetic_thesis": "시각적 주제"}
    lines = [f"- **{label}** {concept[key]}" for key, label in labels.items() if concept.get(key)]
    return "## 아트 디렉션 및 핵심 과업\n\n" + "\n".join(lines) if lines else ""


def build_front_prompt(spec: dict, base_prompt: str) -> str:
    """Wrap the frontend build prompt with mandatory shell-removal & `[화면 개선]` mockup porting rules."""

    o = spec["oneshot"]
    front = o.get("front") or {}
    ui = front.get("ui_improve") or {}
    front_screens = front.get("screens") or []
    intent = o.get("intent") or {}
    kinds = ui.get("kinds") or intent.get("kinds") or [ui.get("shape") or intent.get("kind", "webapp")]
    target = ui.get("shape") or ("kinds" if len(kinds) > 1 else kinds[0])
    mocks = "\n".join(f"- `docs/design/mock/{s['id']}.html` ({s.get('kind', target)}, "
                      f"`{s.get('route') or s.get('surface')}`, {s.get('name', s['id'])})" for s in front_screens)
    shots = "\n".join(f"- `docs/design/shots/{s['id']}-{w}.png`" for s in front_screens
                      for w in shot_widths(s.get("kind", target)))
    freq = o.get("frequency") or {}
    excluded = ", ".join(f"`{f['id']}` ({f['name']})" for f in o.get("features") or [] if freq.get(f["id"]) == "never") or "(none)"
    port = (
        "Any existing frontend code in this repository (e.g., stub components, pages, routes, CSS created during "
        "backend measurement) is a THROWAWAY SHELL — it is NOT a real UI to preserve or patch.\n\n"
        "### Step 1 — Strip the throwaway backend-measurement shell FIRST\n"
        "- Before building the approved screens, locate and **DELETE** all throwaway frontend UI files (old stub "
        "components, pages, layout files, obsolete stylesheets, and unused static HTML/JS) created during backend "
        "build/measurement.\n"
        "- During shell removal retain the backend and build toolchain config (`package.json`, `vite.config.*`, `tsconfig.*`, "
        "Tailwind/PostCSS config, static mount setup), and pinned backend contract tests.\n"
        "- NEVER leave old shell markup hidden behind `display: none`, dead routes, or legacy CSS overrides. "
        "Build the frontend completely fresh from a clean slate.\n\n"
        "### Step 2 — Port the approved HTML mockups faithfully into real components\n"
        "- Design system contract: `docs/design/design-system.json` (integrate `#ui-design-tokens` and "
        "`#ui-shell-styles` directly into the real theme and shared shell).\n"
    ) if target == "webapp" else _native_port(kinds)
    header = (
        "## MANDATORY GREENFIELD PORTING RULES (FROM `[화면 개선]` ADOPTED MOCKUP)\n\n"
        f"{MOCK_SCOPE}"
        "The owner designed and approved the frontend from scratch using the `[화면 개선]` HTML mockup studio.\n"
        f"{port}"
        "- Approved HTML mockups:\n"
        f"{mocks}\n"
        "- Approved screenshots for the selected platforms:\n"
        f"{shots}\n"
        "- Keep the approved visual identity and layout. Refine hierarchy, spacing and artwork where they "
        "obscure the task. Preserve every approved capability and explicit design decision. "
        "Exercise the first task with real data at every supported size. Check a disclosure or "
        "dialog while open. Keep primary commands beside the work and avoid duplicating them in the shell. "
        "Keep illustration, typography and control proportions consistent across states.\n"
        "- Read each HTML mockup, including controls without data-feature. Implement missing operations, "
        "validation and storage in the backend and connect the real UI. Test new operations and exercise "
        "edits through save and reload against the running app. Never hardcode sample data.\n"
        f"- Features marked `never` (MUST NOT exist anywhere in the built UI): {excluded}\n"
        "- After building and testing, verify that no leftover files, styles, or dead components from the deleted "
        "backend shell remain.\n\n"
        "---\n\n"
    )
    if summary := ui.get("summary"):
        header += f"Adopted candidate summary: {summary}\n\n"
    if art := art_section(ui.get("concept") or {}):
        header += art + "\n\n"
    return header + base_prompt


def frontend_markdown(spec: dict, item: dict, front: dict, class_names: dict[str, str]) -> str:
    """Index the approved mockups and the shots captured for each platform."""

    o = spec["oneshot"]
    concept = item.get("concept") or {}
    ui = front.get("ui_improve") or {}
    target = ui.get("shape", "webapp")
    lines = [
        f"# 화면 설계 (화면 개선 파이프라인 채택) — {spec['repo']}",
        "",
        f"- 채택 후보: #{item['id']} ({concept.get('name') or item.get('preset', '')})",
    ]
    if item.get("summary"):
        lines.append(f"- 요약: {item['summary']}")
    if art := art_section(concept):
        lines += ["", art]
    lines += ["", "## 화면 목록", ""]
    for kind in ui.get("kinds") or [target]:
        if target == "kinds":
            lines += [f"## {kind}", ""]
        lines += [f"- 첫 화면: {_goal(o, kind)}", ""]
        for s in front["screens"]:
            if s.get("kind", target) != kind:
                continue
            lines.append(f"### {s['id']} — {s['name']} (`{s.get('route') or s.get('surface')}`)")
            lines.append(f"- 목적: {s['purpose']}")
            lines.append(f"- 기능: {', '.join(f'`{f}`' for f in s['features']) or '(없음)'}")
            lines.append(f"- 목업: `mock/{s['id']}.html`")
            lines.append("- 사진: " + " ".join(f"![{'PC' if w == 1920 else 'Phone'}](shots/{s['id']}-{w}.png)"
                                            for w in shot_widths(kind)))
            lines.append("")
    lines += ["## 기능 배치 (기능 보드)", "", "| 기능 | 빈도 | 화면 |", "| --- | --- | --- |"]
    freq = o.get("frequency") or {}
    for f in o.get("features") or []:
        cls = freq.get(f["id"], f.get("class", "every"))
        placed = ", ".join(s["id"] for s in front["screens"] if f["id"] in s["features"])
        lines.append(f"| {f['name']} (`{f['id']}`) | {class_names.get(cls, cls)} | {placed or '—'} |")
    lines.append("")
    return "\n".join(lines)
