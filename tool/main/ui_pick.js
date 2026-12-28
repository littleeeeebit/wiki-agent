// `[화면 개선]` Live B (`tool/main/ui_live.py`): put into the candidate's page by the relay in front of its dev
// server. The card turns picking on; the element clicked next goes to the card, and the page never sees the click.
(() => {
  let on = false
  const studio = document.currentScript?.hasAttribute('data-studio')
  const mark = document.createElement('div')
  mark.style.cssText = 'position:fixed;pointer-events:none;z-index:2147483647;outline:2px solid #e11d48;' +
    'background:rgba(225,29,72,.08);display:none'
  if (studio) {
    Object.assign(mark.style, { inset: 'auto', margin: 0, padding: 0, border: 0,
      outlineColor: '#2563eb', background: 'rgba(37,99,235,.07)' })
    // Keep the selection visible above a modal dialog without modifying the selected DOM.
    if (mark.showPopover) mark.popover = 'manual'
  }
  const show = () => document.documentElement.appendChild(mark)
  if (document.readyState === 'loading') addEventListener('DOMContentLoaded', show)
  else show()

  // A selector the builder can find in the source: an id ends it, else tags with up to two classes and a place.
  const path = (el) => {
    const parts = []
    while (el && el.nodeType === 1 && el !== document.body && parts.length < 6) {
      const tag = el.tagName.toLowerCase()
      if (el.id) { parts.unshift(`${tag}#${CSS.escape(el.id)}`); break }
      const classes = [...el.classList].slice(0, 2).map((c) => `.${CSS.escape(c)}`).join('')
      const same = el.parentElement ? [...el.parentElement.children].filter((c) => c.tagName === el.tagName) : []
      parts.unshift(tag + classes + (same.length > 1 ? `:nth-of-type(${same.indexOf(el) + 1})` : ''))
      el = el.parentElement
    }
    return parts.join(' > ') || 'body'   // the body itself, right-clicked where nothing else is
  }
  // The run an element sits in: itself or a near ancestor with three or more siblings of the same tag and classes
  // (rows of a list, buttons of a group), and a selector that finds every member.
  const run = (el) => {
    for (let at = el, up = 0; at && at !== document.body && up < 4; at = at.parentElement, up++) {
      const like = at.parentElement ? [...at.parentElement.children].filter((c) => c.tagName === at.tagName
        && c.className === at.className) : []
      if (like.length >= 3) {
        const classes = [...at.classList].slice(0, 2).map((c) => `.${CSS.escape(c)}`).join('')
        const parent = at.parentElement === document.body ? 'body' : path(at.parentElement)
        return { count: like.length, selector: `${parent} > ${at.tagName.toLowerCase()}${classes}` }
      }
    }
    return { count: 0, selector: '' }
  }
  window.__uiPath = path   // the shot's element boxes (`ui_refine.BOXES`) use the same selectors
  window.__uiRun = run
  let hide
  const highlight = (el) => {
    clearTimeout(hide)
    if (!el) {
      if (mark.popover && mark.isConnected) mark.hidePopover()
      mark.style.display = 'none'
      return
    }
    const r = el.getBoundingClientRect()
    Object.assign(mark.style, { display: 'block', left: `${r.left}px`, top: `${r.top}px`, width: `${r.width}px`,
      height: `${r.height}px` })
    if (mark.popover && mark.isConnected && !mark.matches(':popover-open')) mark.showPopover()
  }
  const described = (el) => {
    const copy = el.cloneNode(true)
    for (const hidden of copy.querySelectorAll('script,style,template,iframe,[hidden]')) hidden.remove()
    for (const node of [copy, ...copy.querySelectorAll('*')])
      for (const attr of Array.from(node.attributes))
        if (attr.name.startsWith('on') || attr.name === 'srcdoc' || attr.value.startsWith('data:'))
          node.removeAttribute(attr.name)
    for (const field of [copy, ...copy.querySelectorAll('input, textarea, [contenteditable]')]) {
      if (field.matches('input')) field.removeAttribute('value')
      if (field.matches('textarea, [contenteditable]')) field.textContent = ''
    }
    const text = copy.getAttribute('aria-label') || copy.textContent || ''
    const part = { tag: el.tagName.toLowerCase(), selector: path(el),
      text: text.trim().replace(/\s+/g, ' ').slice(0, 160), html: copy.outerHTML.slice(0, studio ? 4096 : 800), run: run(el) }
    if (!studio) return part
    const style = getComputedStyle(el)
    const css = ['display', 'gap', 'padding', 'color', 'background-color', 'background-image', 'border', 'border-radius',
      'box-shadow', 'font-family', 'font-size', 'font-weight', 'line-height', 'letter-spacing']
    const panel = el.closest('details,dialog,[aria-expanded],[role=dialog]') ||
      el.querySelector('details[open],dialog[open],[aria-expanded=true]')
    const state = panel ? `${path(panel)} open=${panel.hasAttribute('open')} expanded=${panel.getAttribute('aria-expanded')}` : ''
    const children = [...el.children].filter(c => c.getClientRects().length).slice(0, 4).map(c => {
      const s = getComputedStyle(c)
      return `${c.localName} · ${s.display} · ${s.backgroundColor} · ${s.padding} · ${s.gap} · ${s.fontSize}/${s.fontWeight}`
    })
    part.context = [`${innerWidth}×${innerHeight} · ${state}`, css.map(k => k + ':' + style.getPropertyValue(k).slice(0, 160)).join('; '),
      ...children].join('\n').slice(0, 2400)
    return part
  }
  let parts = []
  const choose = (e) => {
    const node = studio && e.target.closest('button,a,summary,label,[role=button],[role=tab]') || e.target
    parts = [node]
    if (studio) {
      let wrapper = false
      for (let el = node.parentElement; el && !el.matches('body,html,main,[role=main]'); el = el.parentElement) {
        const panel = el.matches('details,dialog,form,section,article,nav,header,footer,aside,li,[role],[data-ui-part]')
        if (panel || (!wrapper && el.matches('div[id],div[class]') && el.childElementCount > 1)) {
          parts.push(el)
          wrapper = true
        }
      }
      highlight(node)
    }
    const doc = document.documentElement
    const w = Math.max(1, innerWidth, doc.scrollWidth)
    const h = Math.max(1, innerHeight, doc.scrollHeight)
    parent.postMessage({ type: 'ui-menu', ...described(node), parents: parts.slice(1, 13).map(described), x: e.clientX, y: e.clientY,
      px: Math.min(1, Math.max(0, (e.clientX + scrollX) / w)),
      py: Math.min(1, Math.max(0, (e.clientY + scrollY) / h)) }, '*')
  }

  // A right-click asks the card for a change to the element under it, whether or not picking is on.
  addEventListener('contextmenu', (e) => {
    if (parent === window || !(e.target instanceof Element)) return
    e.preventDefault()
    on = false
    choose(e)
  }, true)

  if (studio) addEventListener('keydown', e => {
    if (e.key === 'Escape' && !e.defaultPrevented && !document.querySelector('dialog[open]')) {
      on = false
      highlight(null)
      parent.postMessage({ type: 'ui-escape' }, '*')
    }
  })
  addEventListener('message', (e) => {
    if (e.source !== parent || !e.data) return
    if (studio && e.data.type === 'ui-highlight' && Number.isInteger(e.data.index)) highlight(parts[e.data.index])
    if (studio && e.data.type === 'ui-locate' && typeof e.data.selector === 'string') {
      let el
      try {
        const { selector, text } = e.data
        const matches = document.querySelectorAll(selector)
        if (matches.length === 1) el = matches[0]
        // An ancestor may have moved. Only use a shorter path when the original label still identifies one part.
        if (!el && text && typeof text === 'string') {
          const leaf = selector.split(' > ').at(-1)
          const parts = [...document.querySelectorAll(leaf)].filter(node => described(node).text.includes(text))
          if (parts.length === 1) el = parts[0]
        }
      } catch { /* Selection may no longer exist. */ }
      for (let p = el; p; p = p.parentElement) if (p.matches('details')) p.open = true
      // A user explicitly asked to reveal this part. Only follow a single, owned disclosure.
      const buttons = [...document.querySelectorAll('button[type=button][aria-controls][aria-expanded=false]')]
        .filter(b => {
          const panel = document.getElementById(b.getAttribute('aria-controls'))
          return el && panel && b.getClientRects().length && !panel.contains(b) &&
            (panel.contains(el) || (el.contains(b) && el.contains(panel)))
        })
      if (buttons.length === 1) buttons[0].click()
      if (!el?.getClientRects().length) return parent.postMessage({ type: 'ui-missing' }, '*')
      parent.postMessage({ type: 'ui-located' }, '*')
      el.scrollIntoView({ block: 'nearest', inline: 'nearest', container: 'nearest', behavior: 'instant' })
      highlight(el)
      hide = setTimeout(() => highlight(null), 2200)
    }
    if (e.data.type !== 'ui-pick') return
    on = !!e.data.on
    if (!on) highlight(null)
  })
  addEventListener('mousemove', (e) => {
    if (!on || !(e.target instanceof Element)) return
    highlight(e.target)
  }, true)
  for (const kind of ['mousedown', 'mouseup', 'click']) addEventListener(kind, (e) => {
    if (!on || !(e.target instanceof Element)) return
    e.preventDefault()
    e.stopImmediatePropagation()
    if (kind !== 'click') return
    const el = e.target
    on = false
    highlight(null)
    if (studio) { choose(e); return }
    parent.postMessage({ type: 'ui-picked', ...described(el) }, '*')
  }, true)
  if (studio) addEventListener('click', e => {
    const link = e.target instanceof Element && e.target.closest('[data-ui-screen],a[href]')
    if (!link) return
    const screen = link.getAttribute('data-ui-screen')
    const href = link.getAttribute('href') || ''
    if (!screen && href.startsWith('#')) return
    if (link.matches('a[href]')) e.preventDefault()
    // A named destination may already be an interactive layer inside this document.
    if (link.matches('summary,[popovertarget],[commandfor]')) return
    const layer = () => [...document.querySelectorAll('dialog[open], [role=dialog]')].find(el => el.getClientRects().length)
    const active = layer(), expanded = link.getAttribute('aria-expanded')
    requestAnimationFrame(() => {
      if (layer() !== active || link.getAttribute('aria-expanded') !== expanded) return
      parent.postMessage({ type: 'ui-open', screen, href }, '*')
    })
  }, true)
})()
