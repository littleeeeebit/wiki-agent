"""Measure the rendered mockup before opening any disclosures."""
import tempfile
import time
from pathlib import Path

from . import refactor, ui_actions, ui_consistency, ui_fonts, ui_improve, ui_page_audit, ui_scan


def check_actions(result, screen, width, marks, record, before=None):
    if repeated := ui_actions.duplicates(before or {}, record):
        result["floor"].append(dict(rule="duplicate-action", tier="floor", source="audit",
                                    what=", ".join(repeated), where=screen["name"], widths=[width]))
    if extra := ui_actions.extra_navigation(before or {}, record, ui_actions.of(screen)):
        result["floor"].append(dict(rule="unexpected-navigation", tier="floor", source="audit",
                                    what=", ".join(extra), where=screen["name"], widths=[width]))
    if marks is None:
        return
    actions = [a for a in ui_actions.of(screen) if str(a["id"]) in marks]
    if not before:
        before = {"elements": [(a["keys"], True) for a in actions]}
    missing = ui_actions.missed(actions, marks, record.get("folded", []), before, record, ui_actions.always(before, set()))
    if missing:
        result["floor"].append(dict(rule="missing-keep-actions", tier="floor", source="audit",
                                    what=", ".join(missing), where=screen["name"], widths=[width]))


def audit_page(page, screen, width, *, mode="mockup", html="", page_errors=(), marks=None, kept_record=None):
    result = ui_page_audit.audit_page(page, screen, width, page_errors=page_errors)
    if mode == "app":
        return result
    m = result["metrics"]
    if ui_consistency.shared_shell(screen) and not m["shell"]:
        m["missing"].append("shell styles or landmarks")
    if m["missing"]:
        result["floor"].append(dict(rule="missing-design-contract", tier="floor", source="audit",
                                    what="Missing " + ", ".join(m["missing"]), where=screen["name"], widths=[width]))
    if marks and kept_record is not None:
        check_actions(result, screen, width, marks, kept_record)
    family = m["body_font"].split(",")[0].strip("'\" ").lower()
    if family in {"malgun gothic", "gulim", "dotum", "batang", "times new roman", "맑은 고딕"} or (
            not m["font_loaded"] and any(family == f.lower() for font in ui_fonts.registry().values() for f in font.families)):
        result["craft"].append(dict(rule="fallback-system-font", tier="reflex", source="audit",
                                    what=f"기본 글꼴로 표시되는지 확인하세요 · {family}", where=screen["name"], widths=[width]))
    return result


def probe_widths(page, screen, width, result, records, marks):
    if screen.get("size") or width != ui_improve.SEEN[-1]:
        return
    vw, vh = ui_improve.viewport(screen, width)
    try:
        result["responsive"] = responsive_checks(page, screen, records, marks)
    finally:
        page.set_viewport_size(dict(width=vw, height=vh))


def responsive_checks(page, screen, records=None, marks=None):
    """Probe the same breakpoints as diagnosis without extra screenshot files or page loads."""
    issues = []
    # Skip reachability until a full capture, retaining shared keys to distinguish contextual actions.
    visible = {key: "drop" if mark == "hide" else mark for key, mark in (marks or {}).items()}
    sizes = [ui_improve.viewport(screen, w) for w in ui_improve.WIDTHS if w not in ui_improve.SEEN]
    # A shorter laptop can use different controls at the same CSS width.
    laptop = ui_improve.KEPT_AT
    sizes.append((laptop, round(laptop * ui_improve.HEIGHT / ui_improve.SEEN[0])))
    for width, height in sizes:
        page.set_viewport_size(dict(width=width, height=height))
        before = (records or {}).get(str(width))
        for problem in ui_page_audit.repeated_features(page, screen):
            issues.append(dict(rule="duplicate-action", tier="floor", source="audit", widths=[width],
                               where=screen["name"], what=problem))
        if before or screen.get("features"):
            check_actions({"floor": issues}, screen, width, visible or None, page.evaluate(ui_improve.KEPT), before)
        wide, cut = page.evaluate("""() => {
          const wide = document.documentElement.scrollWidth > innerWidth + 1
          const cut = [...document.querySelectorAll('button,[role=button],input,select')].find(el => {
            const r = el.getBoundingClientRect()
            if (!r.width || !r.height || r.right <= innerWidth + 1 && r.left >= -1 ||
                !el.checkVisibility({opacityProperty:true,visibilityProperty:true})) return false
            for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
              if (p.scrollWidth > p.clientWidth + 1 && ['auto','scroll'].includes(getComputedStyle(p).overflowX))
                return true
            }
            return false
          })
          return [wide, cut && (cut.ariaLabel || cut.innerText || cut.tagName).slice(0,60)]
        }""")
        if wide or cut:
            issues.append(dict(rule="horizontal-overflow" if wide else "scroll-hidden-control",
                               tier="floor" if wide else "reflex", source="audit", where=screen["name"],
                               what="가로로 넘친다" if wide else f"가로로 스크롤해야 보이는 조작부 · {cut}", widths=[width]))
    return issues


def optional_impeccable_detect(where, html_file, screen, widths, halt, *, color_scheme=None, status=None):
    if status is not None:
        status["impeccable_status"] = "unavailable"
    deadline = time.monotonic() + 15

    class Deadline:
        def is_set(self):
            return halt.is_set() or time.monotonic() >= deadline

    try:
        from playwright.sync_api import sync_playwright
        from .ui_mockups import _loaded

        if halt.is_set() or len(ui_scan.engine(ui_improve.IMPECCABLE)) != 1:
            return []
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile, sync_playwright() as pw:
            context = pw.chromium.launch_persistent_context(
                profile, headless=True, timeout=5000,
                args=["--remote-debugging-address=127.0.0.1", "--remote-debugging-port=0"])
            try:
                port = int((Path(profile) / "DevToolsActivePort").read_text().splitlines()[0])
                for blank in context.pages:
                    blank.close()
                results = []
                context.set_default_timeout(5000)
                for width in widths:
                    if Deadline().is_set():
                        return []
                    vw, vh = ui_improve.viewport(screen, width)
                    with _loaded(context, screen, html_file, vw, vh, color_scheme=color_scheme):
                        results.extend(ui_improve.detected(where, port, vw, Deadline()))
                if status is not None:
                    status["impeccable_status"] = "done"
                return results
            finally:
                context.close()
    except Exception:
        if status is not None:
            status["impeccable_status"] = "failed"
        return []
    finally:
        if status is not None and status.get("impeccable_status") != "done" and time.monotonic() >= deadline:
            status["impeccable_status"] = "timeout"
        if halt.is_set():
            raise refactor.Stop("cancelled")
