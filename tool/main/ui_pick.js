// `[화면 개선]` Live B (`tool/main/ui_live.py`): put into the candidate's page by the relay in front of its dev
// server. The card turns picking on; the element clicked next goes to the card, and the page never sees the click.
(() => {
  let on = false
  const mark = document.createElement('div')
  mark.style.cssText = 'position:fixed;pointer-events:none;z-index:2147483647;outline:2px solid #e11d48;' +
    'background:rgba(225,29,72,.08);display:none'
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
  const described = (el) => ({ tag: el.tagName.toLowerCase(), selector: path(el),
    text: (el.innerText || el.getAttribute('aria-label') || '').trim().slice(0, 160), html: el.outerHTML.slice(0, 800),
    run: run(el) })

  // A right-click asks the card for a change to the element under it, whether or not picking is on.
  addEventListener('contextmenu', (e) => {
    if (parent === window || !(e.target instanceof Element)) return
    e.preventDefault()
    const doc = document.documentElement
    const w = Math.max(1, innerWidth, doc ? doc.scrollWidth : 0)
    const h = Math.max(1, innerHeight, doc ? doc.scrollHeight : 0)
    parent.postMessage({ type: 'ui-menu', ...described(e.target), x: e.clientX, y: e.clientY,
      px: Math.min(1, Math.max(0, (e.clientX + scrollX) / w)),
      py: Math.min(1, Math.max(0, (e.clientY + scrollY) / h)) }, '*')
  }, true)

  addEventListener('message', (e) => {
    if (e.source !== parent || !e.data || e.data.type !== 'ui-pick') return
    on = !!e.data.on
    if (!on) mark.style.display = 'none'
  })
  addEventListener('mousemove', (e) => {
    if (!on || !(e.target instanceof Element)) return
    const r = e.target.getBoundingClientRect()
    Object.assign(mark.style, { display: 'block', left: `${r.left}px`, top: `${r.top}px`, width: `${r.width}px`,
      height: `${r.height}px` })
  }, true)
  for (const kind of ['mousedown', 'mouseup', 'click']) addEventListener(kind, (e) => {
    if (!on || !(e.target instanceof Element)) return
    e.preventDefault()
    e.stopImmediatePropagation()
    if (kind !== 'click') return
    const el = e.target
    on = false
    mark.style.display = 'none'
    parent.postMessage({ type: 'ui-picked', ...described(el) }, '*')
  }, true)
})()
