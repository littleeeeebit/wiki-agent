"""Measure the rendered mockup before opening any disclosures."""
import tempfile
import time
from pathlib import Path

from . import refactor, ui_actions, ui_fonts, ui_improve, ui_scan


MEASURE = r"""phone => {
  const root = document.documentElement, body = document.body, base = getComputedStyle(body)
  let ctx
  function rgb(color) {
    if (color.startsWith('rgb')) return color.match(/[\d.]+/g).map(Number)
    // Convert modern CSS color spaces to sRGB before measuring contrast.
    ctx ??= document.createElement('canvas').getContext('2d',{willReadFrequently:true})
    ctx.clearRect(0,0,1,1)
    ctx.fillStyle = color
    ctx.fillRect(0,0,1,1)
    const [r,g,b,a] = ctx.getImageData(0,0,1,1).data
    return [r,g,b,a/255]
  }
  const blend = (fg, bg) => bg.map((v,i) => v + (fg[i]-v)*(fg[3] ?? 1))
  const backgrounds = new Map()
  function background(el) {
    if (!el) return [255,255,255]
    if (!backgrounds.has(el)) {
      const style = getComputedStyle(el)
      const c = rgb(style.backgroundColor)
      if (style.backgroundImage !== 'none') backgrounds.set(el,null)
      else if ((c[3] ?? 1) === 1) backgrounds.set(el,c.slice(0,3))
      else {
        const parent = background(el.parentElement)
        backgrounds.set(el, parent && blend(c,parent))
      }
    }
    return backgrounds.get(el)
  }
  const lum = c => c.reduce((sum,v,i) => {
    v /= 255
    return sum + [0.2126,0.7152,0.0722][i]*(v <= .04045 ? v/12.92 : ((v+.055)/1.055)**2.4)
  },.05)
  let left=innerWidth, top=innerHeight, right=0, bottom=0, samples=0, heading=0
  const m = {scroll_width:root.scrollWidth, inner_width:innerWidth, scroll_height:root.scrollHeight,
    text_chars:body.innerText.trim().length, body_font:base.fontFamily, low_contrast_count:0,
    native_controls:0, undersized_targets:0, undersized_text:0, controls:0}
  for (const el of [body,...body.querySelectorAll('*')]) {
    const r = el.getBoundingClientRect()
    if (!r.width || !r.height) continue
    const s = getComputedStyle(el)
    if (s.visibility !== 'visible' || !el.checkVisibility({opacityProperty:true})) continue
    const input = el.matches('input,select,textarea')
    const control = input || el.matches('button,a,[role=button],[role=tab]')
    const text = [...el.childNodes].find(n => n.nodeType===3 && n.textContent.trim())
    if (s.overflowX==='hidden' && s.textOverflow!=='ellipsis' && el.scrollWidth>el.clientWidth+4 && el.textContent.trim())
      m.clipped ||= el.tagName+' '+el.textContent.trim().slice(0,40)+' '+(el.scrollWidth-el.clientWidth)+'px'
    if (el.matches('h1,h2')) heading = Math.max(heading,parseFloat(s.fontSize))
    if (!control && !text && !el.matches('img,svg,canvas,video')) continue
    if (r.right>0 && r.bottom>0 && r.left<innerWidth && r.top<innerHeight) {
      left=Math.min(left,Math.max(0,r.left)); top=Math.min(top,Math.max(0,r.top))
      right=Math.max(right,Math.min(innerWidth,r.right)); bottom=Math.max(bottom,Math.min(innerHeight,r.bottom))
    }
    const size = parseFloat(s.fontSize)
    if (control) m.controls++
    const labelled = el.matches('input[type=checkbox],input[type=radio]') &&
      el.closest('label')?.getBoundingClientRect().height >= 40
    if (phone && control && !labelled && r.height<40) m.undersized_targets++
    if (el.matches('input:is([type=checkbox],[type=radio],[type=range],[type=color],[type=hidden])')) continue
    if ((input || text) && size < (phone ? (input ? 16 : 13) : 11)) m.undersized_text++
    if ((el.matches('select') && s.appearance!=='none') ||
        (el.matches('textarea') && s.resize!=='none' && parseFloat(s.paddingLeft)<=2 &&
         parseFloat(s.borderWidth)<=1 && s.appearance!=='none')) m.native_controls++
    if ((!text && !input && !el.matches('button')) || ++samples>120) continue
    const bg = background(el), fg=rgb(s.color)
    if (!bg || fg[3]===0) continue
    const a=lum(bg), b=lum(blend(fg,bg))
    const ratio = Math.max(a/b,b/a)
    if (ratio < (size>=24 || (size>=18.66 && +s.fontWeight>=700) ? 3 : 4.5)) {
      m.low_contrast_count++
      m.example ||= (text?.textContent.trim() || el.tagName).slice(0,50)+' '+ratio.toFixed(2)+':1'
    }
  }
  m.content_coverage=Math.max(0,right-left)*Math.max(0,bottom-top)/(innerWidth*innerHeight)
  m.heading_ratio=heading ? heading/parseFloat(base.fontSize) : null
  m.font_loaded=[...document.fonts].some(f=>f.status==='loaded')
  const tokens=document.querySelector('style#ui-design-tokens')?.textContent || ''
  m.missing=['--ui-bg','--ui-surface','--ui-ink','--ui-accent','--ui-font-sans'].filter(
    t=>!new RegExp(t+'\\s*:').test(tokens) || !getComputedStyle(root).getPropertyValue(t).trim())
  m.shell=!!document.querySelector('style#ui-shell-styles') && !!document.querySelector('[data-ui-shell]')
  return m
}"""


def check_actions(result, screen, width, marks, record, before=None):
    actions = [a for a in ui_actions.of(screen) if str(a["id"]) in marks]
    if not before:
        before = {"elements": [(a["keys"], True) for a in actions]}
    missing = ui_actions.missed(actions, marks, record.get("folded", []), before, record, ui_actions.always(before, set()))
    if missing:
        result["floor"].append(dict(rule="missing-keep-actions", tier="floor", source="audit",
                                    what=", ".join(missing), where=screen["name"], widths=[width]))


def audit_page(page, screen, width, *, html="", page_errors=(), marks=None, kept_record=None):
    m = page.evaluate(MEASURE, width == 375 and not screen.get("size"))
    result = {"floor": [], "craft": [], "metrics": m}

    def issue(rule, what, group="floor"):
        result[group].append(dict(rule=rule, tier="floor" if group == "floor" else "reflex",
                                  source="audit", what=what, where=screen["name"], widths=[width]))

    if m["scroll_width"] > m["inner_width"] + 1:
        issue("horizontal-overflow", f"Horizontal overflow: {m['scroll_width'] - m['inner_width']}px")
    if page_errors:
        issue("page-error", ", ".join(map(str, page_errors))[:500])
    compact_form = m["text_chars"] >= 80 and m["controls"] >= 2
    sparse = width >= 1024 and m["content_coverage"] < .15 and not compact_form
    if (m["text_chars"] < 3 if screen.get("size") else m["text_chars"] < 20 or sparse):
        issue("blank-canvas", f"{m['text_chars']} characters, {m['content_coverage']:.1%} viewport coverage")
    if m["low_contrast_count"]:
        issue("low-contrast", f"{m['low_contrast_count']} low contrast samples including {m['example']}")
    if m.get("clipped"):
        issue("text-overflow", m["clipped"])
    if not screen.get("size") and not m["shell"]:
        m["missing"].append("shell styles or landmarks")
    if m["missing"]:
        issue("missing-design-contract", "Missing " + ", ".join(m["missing"]))
    if marks and kept_record is not None:
        check_actions(result, screen, width, marks, kept_record)
    for key, rule in (("native_controls", "native-form-control"), ("undersized_targets", "undersized-touch-target"),
                      ("undersized_text", "undersized-ui-text")):
        if m[key]:
            issue(rule, f"{rule}: {m[key]}", "craft")
    if m["heading_ratio"] is not None and m["heading_ratio"] < 1.35:
        issue("flat-type-hierarchy", f"Heading/body ratio {m['heading_ratio']:.2f}", "craft")
    if m["body_font"].split(",")[0].strip("'\" ").lower() in {
            "malgun gothic", "gulim", "dotum", "batang", "times new roman", "맑은 고딕"} or (
            not m["font_loaded"] and ui_fonts.registry()):
        issue("fallback-system-font", m["body_font"], "craft")
    return result


def optional_impeccable_detect(where, html_file, screen, widths, halt, *, color_scheme=None):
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
                return results
            finally:
                context.close()
    except Exception:
        return []
    finally:
        if halt.is_set():
            raise refactor.Stop("cancelled")
