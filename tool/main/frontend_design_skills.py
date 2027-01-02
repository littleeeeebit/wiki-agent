"""Frontend turn guidance shared by OneShot, the mockup studio and compaction recovery."""

import re
from pathlib import Path

HUB = Path(__file__).resolve().parents[2]
HEADER = "## Mandatory Frontend Design & Craft Skills"
FRONTEND_ONESHOT_STAGES = frozenset({"front", "r2", "build-front", "critique", "phone", "pc", "r3"})
DEFAULT_USER_SKILL_ROOTS = (Path.home() / ".agents" / "skills", Path.home() / ".gemini" / "config" / "skills")
_FRONTEND = re.compile(
    r"프런트엔드|프론트엔드|화면|디자인|레이아웃|(?<![a-z0-9])(?:frontend|ui|design-system|compose)(?![a-z0-9])"
    r"|\.(?:tsx|jsx|vue|svelte|css|html)(?![a-z0-9])", re.I | re.ASCII)
_ARTIFACTS = ("docs/design/design-system.json", "docs/design/screens.md", "docs/design/frontend.md", "DESIGN.md")


def has_context(text: str) -> bool:
    return HEADER in (text or "")


def _kinds(values):
    if isinstance(values, str):
        values = (values,)
    return tuple(dict.fromkeys(k.strip().lower() for k in values if isinstance(k, str) and k.strip()))


def spec_kinds(spec: dict | None) -> tuple[str, ...]:
    o = (spec or {}).get("oneshot") or {}
    intent = o.get("intent") or {}
    adopted = (o.get("front") or {}).get("ui_improve") or {}
    return _kinds(intent.get("kinds") or adopted.get("kinds") or (intent.get("kind"),))


def is_frontend_spec(spec: dict | None, path: Path | None = None) -> bool:
    if not spec:
        return False
    if (o := spec.get("oneshot")) is not None:
        return str(o.get("stage") or "") in FRONTEND_ONESHOT_STAGES
    source = spec.get("source") or {}
    if source.get("kind") in ("ui", "ui_improve") or source.get("focus") == "ui" or spec.get("ui_improve"):
        return True
    return any(_FRONTEND.search(str(spec.get(field) or "")) for field in ("goal", "done", "out"))


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def discover_skills(kinds: tuple[str, ...] | list[str] = (), *, hub: Path | None = None,
                    user_roots: tuple[Path, ...] | list[Path] | None = None) -> list[dict]:
    platforms = set(_kinds(kinds))
    if user_roots is None:
        user_roots = DEFAULT_USER_SKILL_ROOTS
    found = []

    def add(slug, *references, repo=False):
        for root in ((hub or HUB) / "skills",) if repo else user_roots:
            files = [name for name in ("SKILL.md", *references) if _is_file(root / slug / name)]
            if files:
                found.extend({"slug": slug, "file": name, "path": (root / slug / name).as_posix(),
                              "source": "repo" if repo else "user"} for name in files)
                break

    add("interface-design", repo=True)
    add("design-pass", "studio.md", repo=True)
    if not platforms or "webapp" in platforms:
        add("web-design-guidelines", repo=True)
    guides = ["reference/craft-floor.md"]
    if "android" in platforms:
        guides.append("reference/android.md")
    add("impeccable", *guides)
    for slug in ("emil-design-eng", "apple-design", "better-interface"):
        add(slug)
    if not platforms or platforms & {"webapp", "desktop"}:
        add("animate")
    if platforms & {"webapp", "android"}:
        add("mobile-native")
    return found


def design_artifacts(path: Path | None) -> list[str]:
    return [name for name in _ARTIFACTS if path is not None and _is_file(path / name)]


_FLOOR = """### Paid-Consumer Craft & Motion Floor
- **Paid-App Litmus** Match top App Store, Linear, Craft and Apple Books quality. Avoid developer-console wireframes and generic indie MVPs.
- **Declare Elevation Once** Use tone, a soft offset shadow OR a hairline. Never stack a 1px/1dp border under a soft shadow or box every chip, input, button and row alike.
- **User Mental Model First** Lead with the main task or open-ended input. Examples, presets and quick fills are quiet optional helpers. Oversized sample buttons can look like the only choices.
- **One Intent, One Home** Consolidate competing controls even with different labels. Avoid duplicate log buttons, redundant swipe arrows and rival filter rails.
- **3-Lever Editorial Typography** Pair distinct display titles with UI body sans. Use size + weight + muted opacity together, display tracking -0.02em to -0.03em and tabular-nums for counts. Never clip labels.
- **Domain-Authentic Artwork** Never recycle generic clipart stamps as covers, thumbnails or hero art. Use supplied imagery or typeset real titles and creator/state with varied palette-matched motifs and subtle depth.
- **Art Direction** Use scale, tonal warmth, alignment and intentional negative space to frame the focus. Rebalance accidental voids in split panes. Avoid boxes inside boxes.
- **One Cohesive World** Carry the brand title, shell, header rhythm and typographic voice across sibling screens on each platform.
- **Fluid Motion (Emil + Apple)** Press on pointer-down with scale(0.97) in 100–160ms. Use critically damped springs (damping=1.0, ~0.8 only for momentum flicks/swipes) or cubic-bezier(0.23, 1, 0.32, 1) under 300ms, never ease-in. Allow interruptible drag/card/sheet velocity handoff. Give skeletons directional gradient shimmer, never flat opacity blinking. Respect reduced motion and settle deterministically for captures."""


def design_context(kinds: tuple[str, ...] | list[str] = (), *, path: Path | None = None,
                   compacted: bool = False, hub: Path | None = None,
                   user_roots: tuple[Path, ...] | list[Path] | None = None) -> str:
    platforms = _kinds(kinds)
    lines = [HEADER]
    if compacted:
        lines.append("Context compaction MUST NOT degrade visual taste, hierarchy, motion physics or the adopted "
                     "design system to generic wireframes. Re-apply every craft directive and re-check the listed "
                     "design artifacts before continuing UI work.")
    if skills := discover_skills(platforms, hub=hub, user_roots=user_roots):
        lines.append("### Routed design skills (consult when tools permit)")
        lines.extend(f"- `{skill['path']}`" for skill in skills)
    if artifacts := design_artifacts(path):
        lines.append("### Project design contract")
        lines.extend(f"- `{name}`" for name in artifacts)
    lines.append(_FLOOR)
    if "android" in platforms:
        lines.append("- Android · Use dp/sp, safe insets and 48dp touch targets.")
    if "desktop" in platforms:
        lines.append("- Desktop · Check DPI scaling, resizing, keyboard focus and hover.")
    if "webapp" in platforms:
        lines.append("- Web · Verify responsive reflow, touch and keyboard at 375px and 1920px.")
    return "\n".join(lines)
