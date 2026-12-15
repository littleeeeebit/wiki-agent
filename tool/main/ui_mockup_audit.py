"""Measure the rendered mockup before opening any disclosures."""
import tempfile
import time
from pathlib import Path

from . import refactor, ui_actions, ui_fonts, ui_improve, ui_page_audit, ui_scan


def check_actions(result, screen, width, marks, record, before=None):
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
    if not screen.get("size") and not m["shell"]:
        m["missing"].append("shell styles or landmarks")
    if m["missing"]:
        result["floor"].append(dict(rule="missing-design-contract", tier="floor", source="audit",
                                    what="Missing " + ", ".join(m["missing"]), where=screen["name"], widths=[width]))
    if marks and kept_record is not None:
        check_actions(result, screen, width, marks, kept_record)
    if m["body_font"].split(",")[0].strip("'\" ").lower() in {
            "malgun gothic", "gulim", "dotum", "batang", "times new roman", "맑은 고딕"} or (
            not m["font_loaded"] and ui_fonts.registry()):
        result["craft"].append(dict(rule="fallback-system-font", tier="reflex", source="audit",
                                    what=m["body_font"], where=screen["name"], widths=[width]))
    return result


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
