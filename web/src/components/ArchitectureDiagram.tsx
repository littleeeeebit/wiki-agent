import { useEffect, useMemo, useRef, useState } from 'react'
import { ChevronRight, Network } from 'lucide-react'
import { useMobileLayout } from '@/lib/mobile'
import artwork from '@/assets/station/architecture.svg'

const symbols = ['devices', 'stack', 'checklist', 'book', 'terminal', 'storage', 'event', 'file']

type View = { scale: number; x: number; y: number }
const fitted: View = { scale: 1, x: 0, y: 0 }

// Derive layers from the live flowchart. Retain Mermaid's native geometry
// for clusters and special shapes whose boundaries carry meaning.
function layoutFlow(drawing: SVGSVGElement) {
  if (drawing.querySelector('g.cluster')) return
  const nodes = new Map<string, SVGGElement>()
  const incoming = new Map<string, Set<string>>()
  let width = 270, height = 100
  for (const node of drawing.querySelectorAll<SVGGElement>('g.node')) {
    const id = node.dataset.node
    const box = node.querySelector<SVGRectElement>(':scope > rect.label-container')
    if (!id || nodes.has(id) || !box) return
    nodes.set(id, node)
    incoming.set(id, new Set())
    width = Math.max(width, box.width.baseVal.value + 40)
    height = Math.max(height, box.height.baseVal.value)
  }
  if (!nodes.size) return

  const links = []
  // Mermaid already measured the text. Detached SVGs cannot use getBBox().
  const captions = new Map(Array.from(drawing.querySelectorAll<SVGGElement>('.edgeLabel [data-id]'), label => {
    const rect = label.querySelector<SVGRectElement>('rect.background')
    return [label.dataset.id, { group: label.closest('.edgeLabel'), width: rect?.width.baseVal.value ?? 0,
      height: rect?.height.baseVal.value ?? 0 }] as const
  }))
  for (const link of drawing.querySelectorAll<SVGPathElement>('path.flowchart-link')) {
    const key = link.dataset.id
    if (!key) return
    // An ID may itself contain underscores. Only use an unambiguous pair.
    const pair = key.replace(/^L_/, '').replace(/_\d+$/, '')
    const sources = Array.from(pair.matchAll(/_/g), match => pair.slice(0, match.index))
      .filter(id => nodes.has(id) && nodes.has(pair.slice(id.length + 1)))
    if (sources.length !== 1) return
    const from = sources[0], to = pair.slice(from.length + 1)
    incoming.get(to)!.add(from)
    links.push({ link, from, to, caption: captions.get(key) })
  }

  // Track the longest path to each node, independently of visit order.
  // At a cycle, resume at the shallowest reachable node. Later incoming
  // links are feedback paths and cannot push a sibling down another row.
  const outgoing = new Map(Array.from(nodes.keys(), id => [id, new Set<string>()]))
  for (const { from, to } of links) outgoing.get(from)!.add(to)
  const rows: string[][] = []
  const ranks = new Map<string, number>()
  const pending = new Set(nodes.keys())
  const ready = [...pending].filter(id => !incoming.get(id)!.size)
  let cursor = 0
  while (pending.size) {
    if (cursor === ready.length) {
      const next = [...pending].reduce((a, b) => (ranks.get(a) ?? Infinity) <= (ranks.get(b) ?? Infinity) ? a : b)
      ready.push(next)
    }
    const id = ready[cursor++]
    const rank = ranks.get(id) ?? 0
    rows[rank] ??= []
    rows[rank].push(id)
    pending.delete(id)
    for (const child of outgoing.get(id)!) {
      if (!pending.has(child)) continue
      ranks.set(child, Math.max(rank + 1, ranks.get(child) ?? 0))
      const parents = incoming.get(child)!
      parents.delete(id)
      if (!parents.size) ready.push(child)
    }
  }

  const maxWidth = Math.max(...rows.map(row => row.length))
  // A feedback edge or shortcut still needs the layered layout and an outside return path.
  const chain = rows.length >= 2 && maxWidth === 1 && links.length === rows.length - 1
  if (!chain) width = Math.max(350, width)
  const columns = chain ? (rows.length === 4 ? 2 : Math.min(3, rows.length)) : maxWidth
  const gap = Math.max(64, ...links.map(({ caption }) => (caption?.width ?? 0) + 32))
  const pitch = height + Math.max(60, ...links.map(({ caption }) => (caption?.height ?? 0) + 32))
  const span = chain ? columns * (width + gap) - gap : columns * (width + 140)
  const depth = chain ? Math.ceil(rows.length / columns) : rows.length
  const centers = new Map<string, { x: number; y: number; rank: number }>()
  rows.forEach((row, rank) => row.forEach((id, index) => {
    const node = nodes.get(id)!
    const level = chain ? Math.floor(rank / columns) : rank
    const column = level % 2 ? columns - 1 - rank % columns : rank % columns
    const x = chain ? width / 2 + column * (width + gap) : span * (index + .5) / row.length
    const y = pitch * (level + .5)
    centers.set(id, { x, y, rank: level })
    node.setAttribute('transform', `translate(${x} ${y})`)
    const box = node.querySelector('rect.label-container')!
    box.setAttribute('width', String(width))
    box.setAttribute('height', String(height))
    box.setAttribute('x', String(-width / 2))
    box.setAttribute('y', String(-height / 2))
    const art = node.querySelector('use')
    art?.setAttribute('x', String(14 - width / 2))
    art?.setAttribute('y', '-29')
    art?.setAttribute('width', '58')
    art?.setAttribute('height', '58')
    node.querySelector<SVGGElement>('g.label')?.style.setProperty('translate', '36px 0')
  }))

  let left = 0, right = 0, minX = 0, maxX = span
  for (const { link, from, to, caption } of links) {
    const a = centers.get(from)!, b = centers.get(to)!
    const side = Math.sign(b.x - a.x)
    const sy = a.y + height / 2, ey = b.y - height / 2 - 2
    const mid = (sy + ey) / 2
    let d: string, x: number, y: number
    const half = (caption?.width ?? 0) / 2
    if (chain && a.rank === b.rank) {
      d = `M${a.x + side * width / 2} ${a.y} H${b.x - side * (width / 2 + 2)}`
      x = (a.x + b.x) / 2
      y = a.y - (caption?.height ?? 0) / 2 - 8
    } else if (b.rank === a.rank + 1) {
      const start = a.x + side * 50, end = b.x - side * 50
      const bend = Math.sign(end - start) * 12
      d = side ? `M${start} ${sy} V${mid-12} q0 12 ${bend} 12 H${end-bend} q${bend} 0 ${bend} 12 V${ey}` : `M${a.x} ${sy} V${ey}`
      x = side ? (start + end) / 2 : a.x + (a.x > span / 2 ? -1 : 1) * (half + 12)
      y = mid
      link.style.strokeDasharray = link.classList.contains('edge-pattern-dotted') ? '4 4' : 'none'
    } else {
      const sign = a.x + b.x < span ? -1 : 1
      x = sign < 0 ? -36 * left++ : span + 36 * right++
      y = (a.y + b.y) / 2
      const out = b.rank > a.rank ? 1 : -1
      const exit = a.y + out * (height / 2 + 13)
      const entry = b.y - out * (height / 2 + 13)
      d = `M${a.x + sign*90} ${a.y + out*height/2} V${exit} H${x} V${entry} H${b.x + sign*90} V${b.y - out*(height/2 + 2)}`
      x += sign * (half + 12)
      link.style.strokeDasharray = '5 5'
    }
    link.setAttribute('d', d)
    link.style.stroke = side < 0 ? 'var(--progress)' : side > 0 ? 'var(--added)' : 'var(--ui-accent)'
    minX = Math.min(minX, x - half)
    maxX = Math.max(maxX, x + half)
    caption?.group?.setAttribute('transform', `translate(${x} ${y})`)
  }
  drawing.setAttribute('viewBox', `${minX - 18} 0 ${maxX - minX + 36} ${pitch * depth}`)
}

/** The fitted drawing is the minimum zoom; navigation only targets saved children. */
export function ArchitectureDiagram({ svg, path, childPaths, navigate, stages, select, selected }: {
  stages?: Record<string, { state: string; badge: string }>
  select?: (id: string) => void; selected?: string
  svg: string; path: string; childPaths: string[]; navigate: (path: string) => void
}) {
  const canvas = useRef<HTMLDivElement>(null)
  const portrait = useMobileLayout() === 'portrait'
  const [full, setFull] = useState(false)
  const [view, setView] = useState(fitted)
  const drag = useRef<{ id: number; x: number; y: number } | null>(null)
  const clamp = (next: View): View => {
    const box = canvas.current?.getBoundingClientRect()
    if (!box || next.scale <= 1) return fitted
    return { scale: next.scale,
      x: Math.max(box.width * (1 - next.scale), Math.min(0, next.x)),
      y: Math.max(box.height * (1 - next.scale), Math.min(0, next.y)) }
  }
  const zoom = (factor: number, x?: number, y?: number) => {
    const box = canvas.current?.getBoundingClientRect()
    if (!box) return
    const px = x ?? box.width / 2, py = y ?? box.height / 2
    setView((old) => {
      const scale = Math.max(1, Math.min(8, old.scale * factor))
      return clamp({ scale, x: px - (px - old.x) * scale / old.scale,
        y: py - (py - old.y) * scale / old.scale })
    })
  }
  useEffect(() => {
    const element = canvas.current
    if (!element) return
    const wheel = (event: WheelEvent) => {
      if (!event.deltaY || element.dataset.compact === 'true') return
      event.preventDefault()
      const box = element.getBoundingClientRect()
      zoom(Math.exp(-Math.max(-100, Math.min(100, event.deltaY)) * .002),
        event.clientX - box.left, event.clientY - box.top)
    }
    element.addEventListener('wheel', wheel, { passive: false })
    const resize = new ResizeObserver(() => setView((old) => clamp(old)))
    resize.observe(element)
    return () => { element.removeEventListener('wheel', wheel); resize.disconnect() }
  }, [])
  const { markup, cards } = useMemo(() => {
    const cards: { id: string; icon: string; label: string; file: string; target?: string }[] = []
    // Mermaid may include HTML labels inside foreignObject; parse as browser markup.
    const template = document.createElement('template')
    template.innerHTML = svg
    const drawing = template.content.querySelector('svg')
    if (!drawing) return { markup: svg, cards }
    drawing.setAttribute('width', '100%')
    drawing.setAttribute('height', '100%')
    drawing.style.maxWidth = 'none'
    drawing.style.height = '100%'
    drawing.setAttribute('preserveAspectRatio', 'xMidYMid meet')
    drawing.querySelectorAll<SVGGElement>('g.node, g.cluster').forEach((element, index) => {
      const id = element.id.match(/(?:^|-)flowchart-(.+)-\d+$/)?.[1] ?? element.id
      const target = childPaths.find((child) => child === `${path}/${id}`)
      const lines = Array.from(element.querySelectorAll('.text-outer-tspan'), (line) => line.textContent ?? '')
      const file = lines.length > 1 && /[/.]/.test(lines.at(-1)!) ? lines.pop()! : ''
      const label = lines.join(' ') || element.textContent?.trim() || id
      const icon = symbols[index % symbols.length]
      element.dataset.node = id
      element.dataset.kind = icon
      if (element.classList.contains('node')) cards.push({ id, icon, label, file, target })
      const rect = element.querySelector<SVGRectElement>(':scope > rect.label-container')
      if (rect && element.classList.contains('node')) {
        // Mermaid scopes its generated rules with a diagram ID.
        rect.style.stroke = 'var(--tone)'
        rect.style.fill = 'color-mix(in srgb,var(--tone) 6%,var(--ui-surface-2))'
        const art = document.createElementNS('http://www.w3.org/2000/svg', 'use')
        art.setAttribute('href', `${artwork}#a-${icon}`)
        art.setAttribute('x', String(Number(rect.getAttribute('x')) + 6))
        art.setAttribute('y', '-21')
        art.setAttribute('width', '42')
        art.setAttribute('height', '42')
        element.append(art)
        element.querySelector<SVGGElement>('g.label')?.style.setProperty('translate', '20px 0')
      }
      if (!target) return
      element.dataset.target = target
      element.setAttribute('role', 'button')
      element.setAttribute('tabindex', '0')
      element.setAttribute('aria-label', `${element.textContent?.trim()} · 세부 구조 보기`)
      element.style.cursor = 'pointer'
    })
    layoutFlow(drawing)
    if (stages) for (const element of drawing.querySelectorAll<SVGGElement>('g.node')) {
      const stage = stages[element.dataset.node ?? '']
      const rect = element.querySelector<SVGRectElement>('rect.label-container')
      if (!stage || !rect) continue
      element.dataset.state = stage.state
      element.setAttribute('tabindex', '0')
      element.setAttribute('role', 'button')
      element.setAttribute('aria-label', `${element.textContent?.trim()} · ${stage.badge}`)
      element.style.cursor = 'pointer'
      const badge = document.createElementNS('http://www.w3.org/2000/svg', 'text')
      badge.textContent = stage.badge
      badge.setAttribute('text-anchor', 'middle')
      badge.setAttribute('y', String(rect.height.baseVal.value / 2 - 8))
      badge.setAttribute('x', '33')
      badge.classList.add('stage-badge')
      element.append(badge)
    }
    return { markup: drawing.outerHTML, cards }
  }, [svg, path, childPaths, stages])
  useEffect(() => {
    if (stages) canvas.current?.querySelectorAll<SVGGElement>('[data-node]').forEach(node => {
      node.setAttribute('aria-pressed', String(selected === node.dataset.node))
    })
  }, [markup, selected, stages, full, portrait])
  const open = (target: EventTarget | null, drill = false) => {
    const id = target instanceof Element ? target.closest<SVGGElement>('[data-node]')?.dataset.node : ''
    if (id && select && !drill) return select(id)
    const child = target instanceof Element ? target.closest<SVGGElement>('[data-target]')?.dataset.target : ''
    if (child) navigate(child)
  }
  const compact = portrait && cards.length > 0 && !full
  return <div className="diagram-view">
    {portrait && cards.length > 0 && <button className="diagram-toggle" type="button" onClick={() => {
      setView(fitted)
      setFull(!full)
    }}><Network size={18} />{full ? '목록 보기' : '전체 그림 보기'}</button>}
    {!compact && (
    <div className="diagram-tools">
      <button type="button" onClick={() => setView(fitted)} className="min-h-9 rounded-md border border-border px-2">원래 크기로 보기</button>
      <button type="button" aria-label="구조 확대" onClick={() => zoom(1.25)} disabled={view.scale === 8}
        className="min-h-9 min-w-9 rounded-md border border-border disabled:opacity-50">+</button>
      <button type="button" aria-label="구조 축소" onClick={() => zoom(.8)} disabled={view.scale === 1}
        className="min-h-9 min-w-9 rounded-md border border-border disabled:opacity-50">−</button>
      <span className="text-muted-foreground">{Math.round(view.scale * 100)}% · 휠로 확대 · 우클릭 드래그로 이동</span>
    </div>)}
    <div ref={canvas} data-compact={compact} className="architecture-diagram relative overflow-hidden rounded-md border border-border bg-background select-none"
      tabIndex={0} role="group" aria-label={`${path} 구조 도표`} data-scale={view.scale} data-x={view.x} data-y={view.y}
      onContextMenu={(event) => event.preventDefault()}
      onClick={(event) => open(event.target)}
      onDoubleClick={select ? (event) => open(event.target, true) : undefined}
      onKeyDown={(event) => {
        if (compact) return
        if ((event.key === 'Enter' || event.key === ' ') && event.target !== event.currentTarget) {
          event.preventDefault(); open(event.target)
        } else if (event.key === '+' || event.key === '=') { event.preventDefault(); zoom(1.25) }
        else if (event.key === '-') { event.preventDefault(); zoom(.8) }
        else if (event.key === 'Home') { event.preventDefault(); setView(fitted) }
        else if (event.key.startsWith('Arrow')) {
          event.preventDefault()
          setView((old) => clamp({ ...old, x: old.x + (event.key === 'ArrowLeft' ? 30 : event.key === 'ArrowRight' ? -30 : 0),
            y: old.y + (event.key === 'ArrowUp' ? 30 : event.key === 'ArrowDown' ? -30 : 0) }))
        }
      }}
      onPointerDown={(event) => {
        if (event.button !== 2 || view.scale === 1) return
        event.preventDefault()
        event.currentTarget.setPointerCapture(event.pointerId)
        drag.current = { id: event.pointerId, x: event.clientX, y: event.clientY }
      }}
      onPointerMove={(event) => {
        const start = drag.current
        if (!start || start.id !== event.pointerId) return
        const dx = event.clientX - start.x, dy = event.clientY - start.y
        drag.current = { id: event.pointerId, x: event.clientX, y: event.clientY }
        setView((old) => clamp({ ...old, x: old.x + dx, y: old.y + dy }))
      }}
      onPointerUp={() => { drag.current = null }} onPointerCancel={() => { drag.current = null }}
      onLostPointerCapture={() => { drag.current = null }}>
      {compact ? cards.map(({ id, icon, label, file, target }) =>
        <button type="button" key={id} data-kind={icon} data-node={id} data-state={stages?.[id]?.state} data-target={target} disabled={!select && !target}>
          <svg aria-hidden="true" viewBox="0 0 64 64"><use href={`${artwork}#a-${icon}`} /></svg>
          <span><strong>{label}</strong>{file && <code>{file}</code>}{stages?.[id]?.badge}</span>
          {target && <ChevronRight size={16} />}
        </button>) :
        <div className="absolute inset-0 p-3" style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})`, transformOrigin: '0 0' }}
          dangerouslySetInnerHTML={{ __html: markup }} />}
    </div>
  </div>
}
