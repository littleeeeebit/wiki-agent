"""Rendered page checks shared by the app and mockup captures."""

from collections import Counter


def repeated_features(page, screen):
    """A repeated record has its own target. Match global commands by feature and label or navigation."""
    if not screen.get("features"):
        return []
    commands = page.evaluate(r"""() => {
      const entries = []
      for (const e of document.querySelectorAll('[data-feature]:is(a[href],button,[role=button],[role=link],[role=menuitem])')) {
        if (!e.checkVisibility({opacityProperty:true,visibilityProperty:true}) || !e.getClientRects().length) continue
        const nav = !!e.closest('nav,[role=navigation],[role=menu],[data-ui-shell="nav"],[data-ui-shell="bottom-nav"]')
        if (nav || !e.closest('li,tr,[role=row],[role=listitem],article,[data-ui-item]'))
          entries.push([e.dataset.feature,nav,(e.ariaLabel || e.innerText || '').trim().replace(/\s+/g,' ')])
      }
      return entries
    }""")
    labels = Counter((k, label.casefold()) for k, _, label in commands if label)
    shared = {k for k, nav, _ in commands if nav} & {k for k, nav, _ in commands if not nav}
    repeated = shared | {k for (k, _), count in labels.items() if count > 1}
    return [f"같은 기능의 버튼이 반복됩니다 · {key}. 작업 가까이에 하나만 남기고 항목별 조작은 유지하세요."
            for key in sorted(repeated.intersection(screen["features"]))]


MEASURE = r"""phone => {
  const root = document.documentElement, body = document.body
  const m = {scroll_width:root.scrollWidth, inner_width:innerWidth, scroll_height:root.scrollHeight,
    text_chars:0, body_font:'', low_contrast_count:0, heading_ratio:null, font_loaded:false, shell:false, missing:[],
    main_leaves:0, main_controls:0, main_inputs:0, main_area_ratio:0, main_bbox_coverage:0, main_text_chars:0,
    content_coverage:0, loading_or_empty:false, blank_canvas_only:false, canvas_editor:false,
    native_controls:0, undersized_targets:0, undersized_text:0, controls:0}
  if (!body) return m
  const base = getComputedStyle(body)
  m.body_font=base.fontFamily
  m.text_chars=body.innerText.trim().length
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
  function blankCanvas(el) {
    if (!el.width || !el.height) return true
    const sample=document.createElement('canvas')
    sample.width=sample.height=32
    const ctx=sample.getContext('2d')
    try {
      ctx.drawImage(el,0,0,32,32)
      const pixels=new Uint32Array(ctx.getImageData(0,0,32,32).data.buffer)
      return pixels.every(v=>v===pixels[0])
    } catch { return false }
  }
  const shell='header:not(main header,article header,section header,aside header),nav,' +
    '[role=banner],[role=navigation],[data-ui-shell]:not([data-ui-shell="main"])'
  const area=innerWidth*innerHeight
  let emptyArea=0, largeCanvas=false, busy=false
  const words=[], commands=[]
  let left=innerWidth, top=innerHeight, right=0, bottom=0, samples=0, heading=0
  const clipped = new Set()
  // Cropped artwork can extend beyond the box without clipping a single line of text.
  function clippedText(el, box) {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT)
    const range = document.createRange()
    for (let node; (node = walker.nextNode());) {
      if (!node.textContent.trim() || !node.parentElement.checkVisibility({opacityProperty:true,visibilityProperty:true})) continue
      range.selectNodeContents(node)
      if ([...range.getClientRects()].some(r => r.width && (r.left < box.left-4 || r.right > box.right+4)))
        return node.textContent.trim().slice(0,40)
    }
  }
  for (const el of [body,...body.querySelectorAll('*')]) {
    const s = getComputedStyle(el)
    if (clipped.has(el.parentElement) || s.clip === 'rect(0px, 0px, 0px, 0px)' ||
        /^inset\(50%(?: 50%){0,3}\)$/.test(s.clipPath)) {
      clipped.add(el)
      continue
    }
    const r = el.getBoundingClientRect()
    if (!r.width || !r.height) continue
    if (s.visibility !== 'visible' || !el.checkVisibility({opacityProperty:true})) continue
    const input = el.matches('input,select,textarea,[contenteditable]:not([contenteditable=false])')
    const control = input || el.matches('button,a[href],summary,[role=button],[role=tab],[role=link],[role=menuitem],[role=switch],[role=checkbox]')
    if (el.matches('[data-ui-shell="nav"],[data-ui-shell="bottom-nav"]')) m.app_nav=true
    const nodes = [...el.childNodes].filter(n => n.nodeType===3 && n.textContent.trim())
    const text = nodes[0]
    if (!m.clipped && ['hidden','clip'].includes(s.overflowX) && s.textOverflow!=='ellipsis' &&
        el.scrollWidth>el.clientWidth+4) {
      const cut = clippedText(el, r)
      if (cut) m.clipped = el.tagName+' '+cut
    }
    if (el.matches('h1,h2')) heading = Math.max(heading,parseFloat(s.fontSize))
    const visible=r.right>0 && r.bottom>0 && r.left<innerWidth && r.top<innerHeight
    if (visible && !phone && control && el.matches('button,a[href],[role=button]') &&
        !el.matches('[aria-current=page]') && r.height>=4*parseFloat(base.fontSize) &&
        s.backgroundImage==='none' && !el.querySelector('img,video,canvas,p,small,article')) {
      // Measure the label and icons themselves. A flex row's bounding box includes its empty gaps.
      const range=document.createRange()
      const walker=document.createTreeWalker(el,NodeFilter.SHOW_TEXT)
      let length=0, lines=0
      for(let n; (n=walker.nextNode());) {
        if (!n.textContent.trim() || n.parentElement.closest('svg')) continue
        range.selectNodeContents(n)
        for(const box of range.getClientRects()) {
          if(!box.width || !box.height)continue
          length+=box.width
          lines++
        }
      }
      for(const icon of el.querySelectorAll('svg')) length+=icon.getBoundingClientRect().width
      if(lines===1 && length>0 && length*4<r.width) commands.push(r)
    }
    if (visible && !el.closest(shell)) {
      busy ||= el.matches('[aria-busy=true],[role=progressbar],.spinner,.loading,.empty-state')
      if (control || text || el.matches('img,svg,canvas,video')) {
        const x=Math.max(0,r.left), y=Math.max(0,r.top)
        const endX=Math.min(innerWidth,r.right), endY=Math.min(innerHeight,r.bottom)
        const ratio=(endX-x)*(endY-y)/area
        left=Math.min(left,x); top=Math.min(top,y)
        right=Math.max(right,endX); bottom=Math.max(bottom,endY)
        m.main_leaves++
        if (control) m.main_controls++
        if (input) m.main_inputs++
        words.push(...nodes.map(n=>n.textContent.trim()))
        m.main_area_ratio+=ratio
        if (el.naturalWidth || el.videoWidth || el.matches('svg') && el.childElementCount) m.media=true
        if (el.matches('canvas') && ratio>.15) {
          largeCanvas=true
          if (blankCanvas(el)) emptyArea+=ratio
          else m.media=true
        }
      }
    }
    if (!control && !text) continue
    const size = parseFloat(s.fontSize)
    if (control) m.controls++
    const labelled = el.matches('input[type=checkbox],input[type=radio]') &&
      el.closest('label')?.getBoundingClientRect().height >= 44
    if (phone && control && !labelled && r.height<44) m.undersized_targets++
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
  m.stretched_commands=commands.some((a,i)=>commands.slice(i+1).some(b=>
    Math.max(a.left,b.left)>=Math.min(a.right,b.right) && Math.max(a.top,b.top)<Math.min(a.bottom,b.bottom)
    && a.width+b.width>innerWidth/2))
  m.content_coverage=m.main_bbox_coverage=Math.max(0,right-left)*Math.max(0,bottom-top)/area
  m.main_text_chars=words.join('').length
  m.main_area_ratio=Math.min(1,m.main_area_ratio)
  const mostlyEmptyCanvas=emptyArea>m.main_area_ratio/2
  m.blank_canvas_only=mostlyEmptyCanvas && m.main_controls<4 && m.main_leaves<10
  m.canvas_editor=largeCanvas && m.main_controls>=4
  m.loading_or_empty=m.main_leaves<=6 && !m.main_inputs && (busy ||
    /\b(loading|no (data|results|items|comparisons)|nothing to (show|display))\b|불러오는 중|데이터가 없습니다/i.test(words.join(' ')))
  m.heading_ratio=heading ? heading/parseFloat(base.fontSize) : null
  m.font_loaded=[...document.fonts].some(f=>f.status==='loaded')
  const tokens=document.querySelector('style#ui-design-tokens')?.textContent || ''
  m.missing=['--ui-bg','--ui-surface','--ui-ink','--ui-accent','--ui-font-sans'].filter(
    t=>!new RegExp(t+'\\s*:').test(tokens) || !getComputedStyle(root).getPropertyValue(t).trim())
  m.shell=!!document.querySelector('style#ui-shell-styles') && !!document.querySelector('[data-ui-shell]')
  return m
}"""


def incomplete(m, screen, width):
    if screen.get("surface") in ("passive", "standalone"):
        return m["loading_or_empty"] or (not m.get("media") and m["main_text_chars"] < 3)
    if screen.get("size") and not screen.get("oneshot_kind"):
        return m["text_chars"] < 3
    compact_form = m["main_inputs"] >= 1 and m["main_controls"] >= 2 and m["main_text_chars"] >= 80
    coverage, leaves, area = m["main_bbox_coverage"], m["main_leaves"], m["main_area_ratio"]
    vw = screen["size"][0] if screen.get("size") else width
    sparse = vw >= 1024 and not compact_form and (
        coverage < .08 or (coverage < .15 and (leaves < 12 or area < .08)) or (leaves <= 6 and area < .04))
    short = m["main_text_chars"] < 20 and not m.get("canvas_editor")
    return short or sparse or m["loading_or_empty"] or m["blank_canvas_only"]


def audit_page(page, screen, width, *, page_errors=()):
    vw = screen["size"][0] if screen.get("size") else width
    m = page.evaluate(MEASURE, vw < 768)
    result = {"floor": [], "craft": [], "metrics": m}

    def issue(rule, what, group="floor"):
        result[group].append(dict(rule=rule, tier="floor" if group == "floor" else "reflex",
                                  source="audit", what=what, where=screen.get("name", ""), widths=[width]))

    if m["scroll_width"] > m["inner_width"] + 1:
        issue("horizontal-overflow", f"Horizontal overflow: {m['scroll_width'] - m['inner_width']}px")
    if page_errors:
        issue("page-error", ", ".join(map(str, page_errors))[:500])
    for problem in repeated_features(page, screen):
        issue("duplicate-action", problem)
    if screen.get("surface") == "passive" and m["controls"]:
        issue("passive-controls", "Remove interactive controls from the passive display")
    if screen.get("surface") in ("standalone", "passive") and m.get("app_nav"):
        issue("unexpected-navigation", "Remove the global app menu from this independent view")
    if incomplete(m, screen, width):
        issue("blank-canvas", f"{m['main_text_chars']} main characters, {m['main_leaves']} leaves, "
              f"{m['main_bbox_coverage']:.1%} viewport coverage")
    if m["low_contrast_count"]:
        issue("low-contrast", f"{m['low_contrast_count']} low contrast samples including {m['example']}")
    if m.get("clipped"):
        issue("text-overflow", m["clipped"])
    if m.get("stretched_commands") and vw >= 1024 and (not screen.get("size") or screen.get("oneshot_kind") == "desktop"):
        issue("stretched-commands", "짧은 조작 여러 개가 화면을 가로질러 늘어납니다. "
              "내용에 맞게 줄이고 관련 작업 옆에 모아 주세요.", "craft")
    for key, rule, label in (("native_controls", "native-form-control", "브라우저 기본 모양이 남은 입력 요소"),
                             ("undersized_targets", "undersized-touch-target", "터치 영역이 좁은 곳"),
                             ("undersized_text", "undersized-ui-text", "글자가 너무 작은 곳")):
        if m[key]:
            issue(rule, f"{label} {m[key]}개", "craft")
    if m["heading_ratio"] is not None and m["heading_ratio"] < 1.35:
        issue("flat-type-hierarchy", f"제목과 본문의 크기 차이가 작습니다 · 본문의 {m['heading_ratio']:.2f}배", "craft")
    return result
