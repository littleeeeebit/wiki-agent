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


def _fmt_features(items: list[dict]) -> str:
    if not items:
        return "- (none)"
    return "\n".join(
        f"- `{f['id']}` ({f['name']}): {f['why']} [endpoints: {', '.join(f.get('endpoints') or [])}]"
        for f in items
    )


def concept_text(meta: dict, *, concepts: int, limits: str, labelled: str, direct=False) -> str:
    """The `identity` prompt for greenfield oneshot web apps (`depth: fresh`, zero existing UI kept)."""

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
    return (
        "You are designing the frontend **completely from scratch** (`depth: fresh`) for a brand-new web application "
        "whose backend API is already built and approved.\n\n"
        "CRITICAL — GREENFIELD FROM SCRATCH:\n"
        "- Any existing frontend files in this repository worktree are throwaway backend-measurement shells and will "
        "be DELETED completely before implementation. Do NOT inspect, copy, preserve, or imitate any existing "
        "frontend layout, components, or styles.\n"
        "- Design the screen architecture and visual system from first principles based solely on the product's "
        "purpose and the owner's feature frequency classification.\n"
        f"{SCREEN_SCOPE}"
        f"- UI language: `{ui_lang}` (write screen names, purposes, labels and visible UI copy in {lang_note}).\n"
        f"- Responsive target: `{responsive}` (design both 1920×1080 PC and 375×812 phone layouts independently).\n\n"
        f"Product summary:\n{meta.get('sentence', '')}\n\n"
        f"Confirmed intent:\n{json.dumps(meta.get('intent') or {}, ensure_ascii=False)}\n\n"
        f"First screen goal (owner's words):\n{meta.get('first_screen', '')}\n\n"
        "Owner's Feature Board (Stage 1 — MUST be obeyed strictly):\n\n"
        f"1. `every` (REQUIRED — MUST appear on the primary screen `/` immediately visible without clicking):\n{_fmt_features(grouped['every'])}\n\n"
        f"2. `sometimes` (MAY HIDE — one click away via tab, drawer, modal, or a secondary screen):\n{_fmt_features(grouped['sometimes'])}\n\n"
        f"3. `rarely` (MAY HIDE — settings/secondary screen or tucked behind secondary navigation):\n{_fmt_features(grouped['rarely'])}\n\n"
        f"{debug}"
        f"4. `never` (EXCLUDED — MUST NOT appear on any screen):\n{_fmt_features(grouped['never'])}\n\n"
        f"Served backend API operations (screen routes MUST NOT collide with these paths):\n{api_lines}\n\n"
        "First, decide the minimal, clean set of screens (`screens`, typically 1 to 4 screens). "
        "Exactly one screen must have `\"primary\": true` and `\"path\": \"/\"`, and it must include every `every` feature. "
        "Every `every`, `sometimes`, and `rarely` feature must be assigned to at least one screen; no `never` feature may "
        "be assigned to any screen.\n\n"
        f"Then propose {concepts} genuinely distinct composition concepts for these screens designed together. "
        "Each is a different spatial answer to the product's purpose — what the screen leads with, how workspace regions "
        "are cut, what folds away behind a click — never two colourings or spacings of the same layout. "
        "State each concept's PC layout (1920×1080) and phone layout (375×812) independently.\n\n"
        "Before choosing concepts, infer the interaction archetype (such as dense triage or progressive studio). "
        "Design for the interaction, typography and visual craft. Give each direction a distinct visual signature "
        "on the actual work surface. Name the first visible action and its result at both sizes.\n\n"
        "1. Craft-Native Evolution: perfect the native interaction with clear spatial hierarchy, controlled density and less noise.\n"
        "2. Cross-Domain Structural Transfer: find an unrelated field solving the same cognitive task. Borrow its spatial "
        "grammar, rhythm and hierarchy. Use distinct `analogy_domain` values.\n\n"
        "Anti-cliché: reject generic SaaS dashboard templates, card-in-card grids, and bland default styling.\n\n"
        + ("Use no tools or external references. Return an empty `references` list.\n\n" if direct else
           "Look for excellent public product tours, interactive demos, design systems, curated galleries or apps with WebFetch. "
           "Exclude login/consent walls and dated docs. Describe only the structure to borrow. References: 0 to 2 items "
           "(empty [] allowed when principle-driven).\n\n")
        + "End with a fenced block labelled `ui-concepts`:\n"
        "```ui-concepts\n"
        "{\n"
        '  "screens": [{"name": "<short screen name>", "path": "/", "purpose": "<one-line purpose>", "primary": true, "features": ["<feature_id>"]}],\n'
        '  "hold": "",\n'
        '  "label": "<plain summary line, <= 12 words>",\n'
        '  "concepts": [\n'
        '    {"name": "...", "label": "...", "line": "...", "pc": "...", "phone": "...", '
        '"interaction_archetype": "...", "analogy_domain": "...", "structural_transfer": "...", '
        '"references": [{"url": "https://...", "take": "..."}]}\n'
        "  ]\n"
        "}\n"
        "```\n"
        f"{labelled}\nMaximum characters per string: {limits}. Keep well below the limits. Check both concepts before returning.\n"
    )


def _check_name_and_path(item: dict, idx: int, seen_names: set[str], seen_paths: set[str],
                         api_ops: list[str], errors: list[str]) -> tuple[str, str]:
    name = str(item.get("name") or "").strip()
    path = str(item.get("path") or "").strip()
    if not name or len(name) > 60:
        errors.append(f"`screens[{idx}].name` 은 60자 이하의 비지 않은 이름이다")
    elif name in seen_names:
        errors.append(f"화면 이름 `{name}` 이 겹친다")
    else:
        seen_names.add(name)
    if not path.startswith("/") or " " in path:
        errors.append(f"`screens[{idx}].path` 는 `/` 로 시작하는 경로다")
    elif path in seen_paths:
        errors.append(f"화면 경로 `{path}` 가 겹친다")
    elif route_collides_api(path, api_ops):
        errors.append(f"화면 경로 `{path}` 가 백엔드 API 경로와 겹친다")
    else:
        seen_paths.add(path)
    return name, path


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
            errors.append("늘 쓰는(`every`) 기능은 첫 화면(`/`)에 모두 놓여야 한다: " + ", ".join(missing_every))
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
    known_ids = {f["id"] for f in features}
    api_ops = meta.get("api_ops") or []
    errors: list[str] = []
    parsed: list[dict] = []
    seen_names: set[str] = set()
    seen_paths: set[str] = set()
    primaries: list[set[str]] = []
    placed: set[str] = set()
    for idx, item in enumerate(raw_screens, 1):
        if not isinstance(item, dict):
            errors.append(f"`screens[{idx}]` 는 객체다")
            continue
        name, path = _check_name_and_path(item, idx, seen_names, seen_paths, api_ops, errors)
        purpose = str(item.get("purpose") or "").strip()
        if not purpose or len(purpose) > 300:
            errors.append(f"`screens[{idx}].purpose` 는 300자 이하의 비지 않은 글이다")
        fids = _check_screen_features(item, idx, name, known_ids, freq, placed, errors)
        primary = bool(item.get("primary"))
        if primary:
            primaries.append(set(fids))
            if path != "/":
                errors.append(f"첫 화면(`primary: true`)의 경로는 `/` 여야 한다 (`{path}`)")
        parsed.append({"name": name, "path": path, "purpose": purpose, "primary": primary, "features": fids})
    _check_coverage(primaries, features, freq, placed, errors)
    if errors:
        raise ValueError("\n".join(errors))
    if "dev-debug" in known_ids:
        debug_screen([dict(s, id=f"S{i}", route=s["path"], reached="start" if s["path"] == "/" else "one-click")
                      for i, s in enumerate(parsed, 1)], freq)
    return parsed


def build_screens_and_marks(parsed_screens: list[dict], meta: dict) -> tuple[list[dict], dict[str, str], dict[str, str]]:
    """Build `ui_improve` screen objects, `marks` (`keep`/`hide`), and `mark_reasons` from the board + screen map."""

    by_id = {f["id"]: f for f in meta.get("features") or []}
    freq = meta.get("frequency") or {}
    out_screens: list[dict] = []
    marks: dict[str, str] = {}
    reasons: dict[str, str] = {}
    aid = 1
    for screen in parsed_screens:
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
        out_screens.append({
            "name": screen["name"],
            "path": screen["path"],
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
    return (
        "GREENFIELD ONESHOT DESIGN (FROM SCRATCH):\n"
        f"{SCREEN_SCOPE}"
        "- Do NOT inspect, imitate, or preserve any existing frontend files in the repository worktree — they are "
        "throwaway backend-measurement shells that will be completely deleted before implementation.\n"
        f"- Write all visible UI text in {lang_note}.\n"
        f"- Product: {meta.get('sentence', '')}\n"
        f"- First screen goal: {meta.get('first_screen', '')}\n"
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


def build_front_prompt(spec: dict, base_prompt: str) -> str:
    """Wrap the frontend build prompt with mandatory shell-removal & `[화면 개선]` mockup porting rules."""

    o = spec["oneshot"]
    front = o.get("front") or {}
    ui = front.get("ui_improve") or {}
    front_screens = front.get("screens") or []
    mocks = "\n".join(f"- `docs/design/mock/{s['id']}.html` (`{s['route']}`, {s.get('name', s['id'])})" for s in front_screens)
    shots = "\n".join(f"- `docs/design/shots/{s['id']}-1920.png` / `docs/design/shots/{s['id']}-375.png`" for s in front_screens)
    freq = o.get("frequency") or {}
    excluded = ", ".join(f"`{f['id']}` ({f['name']})" for f in o.get("features") or [] if freq.get(f["id"]) == "never") or "(none)"
    header = (
        "## MANDATORY GREENFIELD PORTING RULES (FROM `[화면 개선]` ADOPTED MOCKUP)\n\n"
        f"{MOCK_SCOPE}"
        "The owner designed and approved the frontend from scratch using the `[화면 개선]` HTML mockup studio.\n"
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
        "- Approved HTML mockups:\n"
        f"{mocks}\n"
        "- Approved 1920×1080 PC and 375×812 phone screenshots:\n"
        f"{shots}\n"
        "- Faithfully match the approved visual hierarchy, typography, colours, spacing, and responsive PC/phone "
        "layouts from the HTML mockups.\n"
        "- Exercise the first task with real data on a short laptop screen and a phone. Check a disclosure or "
        "dialog while open. Keep primary commands beside the work and avoid duplicating them in the shell. "
        "Preserve the approved illustration, typography and control proportions across states.\n"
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
    return header + base_prompt


def frontend_markdown(spec: dict, item: dict, front: dict, class_names: dict[str, str]) -> str:
    """Human-readable `docs/design/frontend.md` committed alongside the adopted HTML mockups."""

    o = spec["oneshot"]
    concept = item.get("concept") or {}
    lines = [
        f"# 화면 설계 (화면 개선 파이프라인 채택) — {spec['repo']}",
        "",
        f"- 첫 화면: {o.get('first_screen', '')}",
        f"- 채택 후보: #{item['id']} ({concept.get('name') or item.get('preset', '')})",
    ]
    if item.get("summary"):
        lines.append(f"- 요약: {item['summary']}")
    lines += ["", "## 화면 목록", ""]
    for s in front["screens"]:
        lines.append(f"### {s['id']} — {s['name']} (`{s['route']}`)")
        lines.append(f"- 목적: {s['purpose']}")
        lines.append(f"- 기능: {', '.join(f'`{f}`' for f in s['features']) or '(없음)'}")
        lines.append(f"- 목업: `mock/{s['id']}.html`")
        lines.append(f"- 사진: ![PC](shots/{s['id']}-1920.png) ![Phone](shots/{s['id']}-375.png)")
        lines.append("")
    lines += ["## 기능 배치 (기능 보드)", "", "| 기능 | 빈도 | 화면 |", "| --- | --- | --- |"]
    placed = {fid: s["id"] for s in front["screens"] for fid in s["features"]}
    freq = o.get("frequency") or {}
    for f in o.get("features") or []:
        cls = freq.get(f["id"], f.get("class", "every"))
        lines.append(f"| {f['name']} (`{f['id']}`) | {class_names.get(cls, cls)} | {placed.get(f['id'], '—')} |")
    lines.append("")
    return "\n".join(lines)
