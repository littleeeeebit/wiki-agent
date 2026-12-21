import { useEffect, useMemo, useRef, useState } from 'react'
import { ChevronRight, Network } from 'lucide-react'
import { useMobileLayout } from '@/lib/mobile'
import artwork from '@/assets/station/architecture.svg'

const symbols = ['devices', 'stack', 'checklist', 'book', 'terminal', 'storage', 'event', 'file']

type View = { scale: number; x: number; y: number }
const fitted: View = { scale: 1, x: 0, y: 0 }

type Point = { x: number; y: number }
type Box = Point & { width: number; height: number }

function roundedPath(points: Point[]) {
  const toward = (p: Point, q: Point, distance: number) =>
    `${p.x + Math.sign(q.x - p.x) * distance} ${p.y + Math.sign(q.y - p.y) * distance}`
  const length = (p: Point, q: Point) => Math.abs(p.x - q.x) + Math.abs(p.y - q.y)
  let path = `M${points[0].x} ${points[0].y}`
  for (let i = 1; i < points.length - 1; i++) {
    const p = points[i], before = points[i - 1], after = points[i + 1]
    const radius = Math.min(10, length(p, before) / 2, length(p, after) / 2)
    path += ` L${toward(p, before, radius)} Q${p.x} ${p.y} ${toward(p, after, radius)}`
  }
  const last = points.at(-1)!
  return `${path} L${last.x} ${last.y}`
}

function labelPosition(preferred: Box, points: Point[], occupied: Box[]) {
  const { width, height } = preferred
  const clear = ({ x, y }: Point) => occupied.every(box =>
    Math.abs(x - box.x) >= (width + box.width) / 2 + 8 || Math.abs(y - box.y) >= (height + box.height) / 2 + 8)
  if (clear(preferred)) return preferred
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1], b = points[i]
    const dx = Math.sign(b.x - a.x), dy = Math.sign(b.y - a.y)
    const length = Math.abs(a.x - b.x) + Math.abs(a.y - b.y)
    for (let step = 0; step < length / 2; step += 12) {
      for (const sign of [1, -1]) {
        const x = (a.x + b.x) / 2 + sign * step * dx, y = (a.y + b.y) / 2 + sign * step * dy
        for (const side of [0, -1, 1]) {
          const box = { x: x + side * dy * (width / 2 + 10), y: y + side * dx * (height / 2 + 10), width, height }
          if (clear(box)) return box
        }
      }
    }
  }
  // If a dense join fills the whole segment, use the nearest free space in the same row.
  const candidates = occupied.flatMap(box => [-1, 1].map(sign =>
    ({ ...preferred, x: box.x + sign * ((width + box.width) / 2 + 9) })))
  return candidates.sort((a, b) => Math.abs(a.x - preferred.x) - Math.abs(b.x - preferred.x)).find(clear)!
}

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
    height = Math.max(height, box.height.baseVal.value + 16)
  }
  if (!nodes.size) return

  const links = []
  // Mermaid already measured the text. Detached SVGs cannot use getBBox().
  const captions = new Map(Array.from(drawing.querySelectorAll<SVGGElement>('.edgeLabel [data-id]'), label => {
    const rect = label.querySelector<SVGRectElement>('rect.background')
    if (rect?.width.baseVal.value) {
      rect.x.baseVal.value -= 5
      rect.width.baseVal.value += 10
    }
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
  const hasBackEdge = links.some(({ from, to }) => (ranks.get(from) ?? 0) >= (ranks.get(to) ?? 0))
  const chain = rows.length >= 2 && maxWidth === 1 && !hasBackEdge
  if (!chain) width = Math.max(350, width)
  const columns = chain ? (rows.length === 4 ? 2 : Math.min(3, rows.length)) : maxWidth
  const gap = Math.max(64, ...links.map(({ caption }) => (caption?.width ?? 0) + 32))
  const span = chain ? columns * (width + gap) - gap : columns * (width + 140)
  const levelOf = (rank: number) => chain ? Math.floor(rank / columns) : rank
  const depth = levelOf(rows.length - 1) + 1

  // Reserve separate horizontal tracks above/below each row before positioning the cards.
  const tracks = Array<number>(depth + 1).fill(0)
  const routes = links.map(edge => {
    const from = ranks.get(edge.from) ?? 0, to = ranks.get(edge.to) ?? 0
    if (to === from + 1) return { ...edge, detour: null }
    const a = levelOf(from), b = levelOf(to)
    const feedback = to <= from
    const exit = b > a ? a + 1 : a, entry = feedback ? b + 1 : b
    const local = chain && exit === entry
    const start = ++tracks[exit], end = local ? start : ++tracks[entry]
    return { ...edge, detour: { exit, entry, start, end, local, feedback } }
  })
  const spacing = Math.max(44, ...links.map(({ caption }) => (caption?.height ?? 0) + 16))
  const tops: number[] = [0]
  for (let i = 1; i < depth; i++) tops.push(tops[i - 1] + height + 16 + (tracks[i] + 1) * spacing)
  const trackY = (gap: number, slot: number) => gap === 0 ? -(slot - .5) * spacing
    : tops[gap - 1] + height + 8 + (slot + .5) * spacing
  const centers = new Map<string, Point>()
  const occupied: Box[] = []
  rows.forEach((row, rank) => row.forEach((id, index) => {
    const node = nodes.get(id)!
    const level = levelOf(rank)
    const column = level % 2 ? columns - 1 - rank % columns : rank % columns
    const x = chain ? width / 2 + column * (width + gap) : span * (index + .5) / row.length
    const y = tops[level] + height / 2
    centers.set(id, { x, y })
    occupied.push({ x, y, width, height })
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
    if (node.dataset.target) {
      const hint = document.createElementNS('http://www.w3.org/2000/svg', 'text')
      hint.textContent = '세부 ▸'
      hint.setAttribute('text-anchor', 'end')
      hint.setAttribute('x', String(width / 2 - 12))
      hint.setAttribute('y', String(20 - height / 2))
      hint.classList.add('detail-hint')
      node.append(hint)
    }
  }))

  const lanes = { left: 0, right: 0 }
  let minX = 0, maxX = span, minY = 0, maxY = tops[depth - 1] + height
  const include = ({ x, y }: Point, w = 0, h = 0) => {
    minX = Math.min(minX, x - w / 2)
    maxX = Math.max(maxX, x + w / 2)
    minY = Math.min(minY, y - h / 2)
    maxY = Math.max(maxY, y + h / 2)
  }
  for (const { link, from, to, caption, detour } of routes) {
    const a = centers.get(from)!, b = centers.get(to)!
    const side = Math.sign(b.x - a.x)
    const half = (caption?.width ?? 0) / 2
    let points: Point[], x: number, y: number
    if (detour) {
      const { exit, entry, start, end, local, feedback } = detour
      const sum = a.x + b.x
      const sign = Math.abs(sum - span) < .01 ? (lanes.left <= lanes.right ? -1 : 1) : Math.sign(sum - span)
      const port = (gap: number, slot: number) => width * (.24 + .18 * slot / tracks[gap])
      const sx = a.x + (local ? side || 1 : sign) * port(exit, start)
      const tx = b.x + (local ? -side || -1 : sign) * port(entry, end)
      const sy = trackY(exit, start), ty = trackY(entry, end)
      points = [{ x: sx, y: a.y + Math.sign(sy - a.y) * height / 2 }, { x: sx, y: sy }]
      if (local) {
        x = (sx + tx) / 2
        y = sy
      } else {
        const lane = sign < 0 ? -64 * ++lanes.left : span + 64 * ++lanes.right
        points.push({ x: lane, y: sy }, { x: lane, y: ty })
        x = lane + sign * (half + 10)
        y = (sy + ty) / 2
      }
      points.push({ x: tx, y: ty }, { x: tx, y: b.y + Math.sign(ty - b.y) * (height / 2 + 2) })
      link.style.strokeDasharray = feedback ? '6 4' : '8 4'
      link.dataset.route = feedback ? 'feedback' : 'skip'
    } else if (chain && a.y === b.y) {
      points = [{ x: a.x + side * width / 2, y: a.y }, { x: b.x - side * (width / 2 + 2), y: b.y }]
      x = (a.x + b.x) / 2
      y = a.y - (caption?.height ?? 0) / 2 - 8
    } else {
      const start = a.x + side * 50, end = b.x - side * 50
      y = a.y + height / 2 + 8 + spacing / 2
      x = side ? (start + end) / 2 : a.x + (a.x > span / 2 ? -1 : 1) * (half + 12)
      points = [{ x: start, y: a.y + height / 2 }]
      if (side) points.push({ x: start, y }, { x: end, y })
      points.push({ x: end, y: b.y - height / 2 - 2 })
    }
    if (!detour) link.style.strokeDasharray = link.classList.contains('edge-pattern-dotted') ? '4 4' : 'none'
    link.setAttribute('d', roundedPath(points))
    points.forEach(point => include(point))
    for (const part of [link, caption?.group]) {
      part?.setAttribute('data-from', from)
      part?.setAttribute('data-to', to)
    }
    if (caption?.group && caption.width) {
      const box = labelPosition({ x, y, width: caption.width, height: caption.height }, points, occupied)
      occupied.push(box)
      include(box, box.width, box.height)
      caption.group.setAttribute('transform', `translate(${box.x} ${box.y})`)
    }
  }
  drawing.setAttribute('viewBox', `${minX - 18} ${minY - 18} ${maxX - minX + 36} ${maxY - minY + 36}`)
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
  const [hovered, setHovered] = useState<string>()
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
    canvas.current?.querySelectorAll<SVGElement>('[data-from][data-to]').forEach(edge => {
      const { from, to } = edge.dataset
      const active = hovered ?? selected
      edge.classList.toggle('connected', !!active && (from === active || to === active))
      edge.classList.toggle('dimmed', !!hovered && from !== hovered && to !== hovered)
    })
  }, [markup, selected, hovered, stages, full, portrait])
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
      onPointerOver={event => {
        if (event.pointerType === 'mouse' && event.target instanceof Element)
          setHovered(event.target.closest<SVGGElement>('g.node')?.dataset.node)
      }}
      onPointerLeave={() => setHovered(undefined)}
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
