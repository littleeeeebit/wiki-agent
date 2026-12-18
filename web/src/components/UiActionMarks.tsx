import { useCallback, useContext, useEffect, useId, useRef, useState } from 'react'
import type { Action, Candidates } from '@/components/UiCandidates'
import type { Screen } from '@/components/UiImprove'
import { RatioSeg, Seg, card, heading } from '@/components/UiKit'
import { PC, RATIOS } from '@/components/UiRatio'
import * as api from '@/lib/api'
import { PictureRoot } from '@/lib/picture'
import { cn } from '@/lib/utils'

type Marks = Record<string, string>
type Rect = [number, number, number, number]
type Shot = { size: [number, number]; actions: Record<string, Rect[]> }
type Boxes = { screens: Record<string, { widths: Record<string, Shot>; visible_at: Record<string, string[]> }> }
const names: Marks = { keep: '남김', hide: '숨김', drop: '뺌' }
const markOf = (marks: Marks, id: number) => marks[String(id)] ?? 'keep'
const maxInsets = 3
const tones: Marks = { keep: 'bg-added/10 text-added', hide: 'bg-wait/15 text-wait', drop: 'bg-destructive/10 text-destructive' }
const stableKeys = (a: Action) => a.keys.filter(k => !/^id:(base-ui-|radix-|:r|_r_)/.test(k))
const signature = (a: Action) => {
  const keys = stableKeys(a)
  return keys.length ? JSON.stringify([...new Set(keys)].sort()) : undefined
}
const actions = (s: Screen) => s.composition?.actions ?? []
const labels = (a: Action) => [...new Set(stableKeys(a)
  .sort((a, b) => Number(/^(id|name|testid):/.test(a)) - Number(/^(id|name|testid):/.test(b)))
  .map(k => k.slice(k.indexOf(':') + 1)))]

function Preview({ src, title, shot, marks, focus, selected, jump, clear }: {
  src: string; title: string; shot?: Shot; marks: Marks; focus?: number; jump: (id: number) => void
  selected?: number; clear: () => void
}) {
  const mask = useId()
  const pane = useRef<HTMLDivElement>(null)
  const rects = focus === undefined ? [] : shot?.actions[focus] ?? []
  const insets = selected === undefined ? [] : shot?.actions[selected] ?? []
  const [w, h] = shot?.size ?? [1, 1]
  const center = rects.length ? rects[0][1] + rects[0][3] / 2 : undefined
  const reveal = useCallback(() => {
    const el = pane.current
    if (el && center !== undefined) el.scrollTo({ top: center * el.scrollHeight - el.clientHeight / 2, behavior: 'smooth' })
  }, [center])
  useEffect(reveal, [reveal, focus])
  // Smaller targets paint last so a nested button wins the hit test.
  const targets = Object.entries(shot?.actions ?? {}).flatMap(([key, boxes]) => boxes.map(box => ({ id: Number(key), box })))
    .sort((a, b) => b.box[2] * b.box[3] - a.box[2] * a.box[3])
  return <div className="min-w-0 overflow-hidden rounded-lg border border-border bg-background">
    <div ref={pane} onClick={clear} className="max-h-[48vh] overflow-y-auto @4xl:max-h-[65vh]">
      <div className="relative mx-auto" style={{ maxWidth: shot?.size[0] }}>
        <img src={src} alt={title} onLoad={reveal} className="block h-auto w-full" />
        <svg aria-hidden="true" className="absolute inset-0 size-full" viewBox="0 0 1 1" preserveAspectRatio="none">
          {rects.length > 0 && <>
            <defs><mask id={mask} maskUnits="userSpaceOnUse" x="0" y="0" width="1" height="1">
              <rect width="1" height="1" fill="white" />
              {rects.map(([x,y,width,height], i) => <rect key={i} {...{ x,y,width,height }} fill="black" />)}
            </mask></defs>
            <rect width="1" height="1" fill="black" opacity=".23" mask={`url(#${mask})`} />
          </>}
          {targets.map(({ id, box: [x,y,width,height] }, i) => {
            const mark = markOf(marks, id)
            const color = !rects.length && mark === 'hide' ? 'var(--wait)'
              : !rects.length && mark === 'drop' ? 'var(--destructive)' : undefined
            return <rect key={i} {...{ x,y,width,height }} className="cursor-pointer" onClick={e => { e.stopPropagation(); jump(id) }}
              fill={color ?? 'transparent'} fillOpacity=".09" stroke={color ?? 'none'}
              strokeWidth="1.5" vectorEffect="non-scaling-stroke" />
          })}
          {rects.map(([x,y,width,height], i) => <g key={i} pointerEvents="none" fill="none">
            <rect {...{ x,y,width,height }} stroke="white" strokeWidth="5" vectorEffect="non-scaling-stroke" />
            <rect {...{ x,y,width,height }} stroke="var(--primary)" strokeWidth="3" vectorEffect="non-scaling-stroke" />
          </g>)}
        </svg>
      </div>
    </div>
    {insets.length > 0 && <div role="group" className="flex gap-2 overflow-x-auto border-t border-border p-2" aria-label="선택 영역 확대">
      {insets.length > maxInsets && <span className="sticky left-0 z-10 shrink-0 self-center rounded bg-card px-2 py-1">+{insets.length - maxInsets}</span>}
      {insets.slice(0, maxInsets).map(([x,y,bw,bh], i) => {
        const width = Math.min(w, Math.max(150, bw*w + 24))
        const height = Math.min(h, Math.max(54, bh*h + 16))
        const left = Math.max(0, Math.min(w-width, (x+bw/2)*w - width/2))
        const top = Math.max(0, Math.min(h-height, (y+bh/2)*h - height/2))
        return <svg key={i} viewBox={`${left} ${top} ${width} ${height}`} className="h-24 max-w-full shrink-0 rounded border border-border">
          <image href={src} width={w} height={h} />
          <rect x={x*w} y={y*h} width={bw*w} height={bh*h} fill="none" stroke="var(--primary)" vectorEffect="non-scaling-stroke" />
        </svg>
      })}
    </div>}
  </div>
}

export function ActionMarks({ path, screens, candidates, marks, setMarks, working, t }: {
  path: string; screens: Screen[]; candidates: Candidates; marks: Marks; setMarks: (m: Marks) => void; t: (s: string) => string
  working: boolean
}) {
  const repo = useContext(PictureRoot)
  const [boxes, setBoxes] = useState<Boxes | null>()
  const [index, setIndex] = useState(0)
  const [width, setWidth] = useState(PC)
  const [filter, setFilter] = useState('all')
  const [query, setQuery] = useState('')
  const [selected, select] = useState<number>()
  const [hover, setHover] = useState<number>()
  const [status, setStatus] = useState('저장됨')
  const queue = useRef(Promise.resolve())
  const latest = useRef(marks)
  const list = useRef<HTMLDivElement>(null)
  const screen = screens[index] ?? screens[0]
  const data = boxes?.screens[screen.name]
  const viewport = screen.size?.[0] ?? width
  const shot = data?.widths[viewport]
  const picture = screen.shots[viewport] ?? (screen.size && Object.values(screen.shots)[0])
  const hasPictures = screens.some((s) => Object.keys(s.shots ?? {}).length > 0)
  const all = screens.flatMap(actions)
  const current = actions(screen)
  const original = candidates.ai_marks
  const changed = (a: Action) => !!original?.[a.id] && markOf(marks, a.id) !== original[a.id]
  const removed = (a: Action) => markOf(marks, a.id) !== 'keep'
  const hidden = current.filter(removed).length
  const shown = current.filter(a => (filter === 'all' || (filter === 'changed' ? changed(a) : filter === 'keep' ? !removed(a) : removed(a)))
    && [a.do, t(a.do), ...labels(a)].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  const picked = shown.find(a => a.id === selected)?.id
  const focus = shown.find(a => a.id === hover)?.id ?? picked

  function clear() {
    select(undefined)
    setHover(undefined)
  }

  useEffect(() => {
    function escape(event: KeyboardEvent) {
      if (event.key === 'Escape') clear()
    }
    window.addEventListener('keydown', escape)
    return () => window.removeEventListener('keydown', escape)
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    api.get(`${path}/action-boxes`, repo, controller.signal).then(r => api.json<Boxes>(r, '컨트롤 위치'))
      .then(setBoxes).catch(() => { if (!controller.signal.aborted) setBoxes(null) })
    return () => controller.abort()
  }, [path, repo])

  function changeScreen(next: number) {
    clear()
    setIndex(next)
  }

  function save(patch: Marks = {}) {
    const next = { ...latest.current, ...patch }
    latest.current = next
    setMarks(next)
    setStatus('저장 중…')
    queue.current = queue.current.then(async () => {
      if (next !== latest.current) return
      const url = `${path}/candidates/marks`
      const response = await api.post(url, { marks: next }, 'PUT', repo, { keepalive: true })
      await api.json(response, '표시 저장')
      if (next === latest.current) setStatus('저장됨')
    }).catch(() => { if (next === latest.current) setStatus('저장 실패 · 다시 시도') })
  }

  function jump(id: number) {
    if (!shown.some(a => a.id === id)) { setFilter('all'); setQuery('') }
    select(id)
    setHover(undefined)
    requestAnimationFrame(() => {
      const pane = list.current
      const row = pane?.querySelector<HTMLElement>(`[data-action="${id}"]`)
      if (pane && row) pane.scrollTo({ top: row.offsetTop - (pane.clientHeight - row.offsetHeight)/2, behavior: 'smooth' })
    })
  }

  return <section className={cn(card, 'space-y-3')}>
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
      <h3 className={heading}>남길 일과 뺄 일</h3>
      <div className="flex flex-wrap gap-x-3 tabular-nums text-muted-foreground">
        <span>전체 {all.length}</span>
        {Object.entries(names).map(([key, name]) => <span key={key} className={cn(key === 'hide' && 'text-wait', key === 'drop' && 'text-destructive')}>
          {name} {all.filter(a => markOf(marks, a.id) === key).length}</span>)}
        {original && <span>내가 바꿈 {all.filter(changed).length}</span>}
      </div>
      <div role="status" className="ml-auto text-muted-foreground">{status.startsWith('저장 실패')
        ? <button disabled={working} className="text-destructive underline" onClick={() => save()}>{status}</button> : status}</div>
    </div>
    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3">
      {screens.length > 1 ? <div className="flex min-w-0 max-w-full items-center gap-2">
        <button aria-label="이전 화면" disabled={!index} className="p-1 disabled:opacity-30" onClick={() => changeScreen(index-1)}>←</button>
        <select aria-label="검토 화면" value={index} onChange={e => changeScreen(Number(e.target.value))}
          className="min-w-0 max-w-80 rounded-md border border-border bg-card px-2 py-1.5">
          {screens.map((s, i) => <option key={s.name} value={i}>{i+1}. {t(s.name)} · 숨김·뺌 {actions(s).filter(removed).length}</option>)}
        </select>
        <button aria-label="다음 화면" disabled={index === screens.length-1} className="p-1 disabled:opacity-30" onClick={() => changeScreen(index+1)}>→</button>
        <span className="text-muted-foreground">{index+1}/{screens.length}</span>
      </div> : <strong>{t(screen.name)}</strong>}
      {hasPictures && (screen.size ? <span>{screen.size.join(' × ')}</span> : <RatioSeg width={width} setWidth={setWidth} />)}
    </div>
    <div className="flex flex-wrap items-center gap-2">
      <Seg label="표시 필터" value={filter} onChange={setFilter} options={[
        ['all', '전체'], ['hidden', `숨김·뺌 먼저 (${hidden})`], ['keep', `남김 (${current.length-hidden})`],
        ...(original ? [['changed', `내가 바꾼 것 (${current.filter(changed).length})`] as [string, string]] : [])]} />
      <input type="search" aria-label="일과 화면 문구 검색" placeholder="일과 화면 문구 검색" value={query}
        onChange={e => setQuery(e.target.value)} className="ml-auto min-w-0 rounded-md border border-border bg-background px-3 py-1.5" />
    </div>
    <div className={cn('grid items-start gap-4', hasPictures && '@4xl:grid-cols-[minmax(0,1.45fr)_minmax(340px,1fr)]')}>
      {hasPictures && <div className="min-w-0 space-y-2 @4xl:sticky @4xl:top-4">
        {picture ? <Preview key={picture} src={`/api/image?${new URLSearchParams({ repo, path: picture })}`}
          title={`${screen.name} · ${viewport}px`} shot={shot} marks={marks} focus={focus} selected={picked} jump={jump} clear={clear} />
          : <p>이 폭의 사진이 없습니다.</p>}
        <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
          <p>{boxes === null ? '컨트롤 위치를 불러오지 못했습니다.'
            : !boxes ? '컨트롤 위치를 불러오는 중…' : '사진에서 컨트롤을 누르면 해당 일로 이동합니다.'}</p>
          <button disabled={picked === undefined} onClick={clear} aria-keyshortcuts="Escape"
            className="shrink-0 rounded border border-border px-2 py-1 text-foreground disabled:opacity-40">선택 해제</button>
        </div>
      </div>}
      <div key={screen.name} ref={list} className={cn('relative max-h-[75vh] overflow-y-auto pr-1',
        hasPictures ? 'space-y-2' : 'grid gap-2 @3xl:grid-cols-2')}>
        {!shown.length && <p className="py-4 text-center text-muted-foreground">조건에 맞는 일이 없습니다.</p>}
        {shown.map(a => {
          const id = a.id
          const mark = markOf(marks, id)
          const chips = labels(a)
          const reason = candidates.mark_reasons?.[id]
          const visible = data?.visible_at[id]
          const here = visible?.includes(String(viewport))
          const elsewhere = !screen.size && !shot?.actions[id] && RATIOS.find(([v]) =>
            v !== viewport && (data?.widths[v]?.actions[id]?.length || (!here && visible?.includes(String(v)))))
          const identity = signature(a)
          const shared = identity && (changed(a) || (!original && selected === id)) ? screens.filter(s => s !== screen)
            .map(s => actions(s).filter(other => markOf(marks, other.id) !== mark && signature(other) === identity))
            .filter(group => group.length) : []
          return <article key={id} data-action={id} onMouseEnter={() => setHover(id)} onMouseLeave={() => setHover(undefined)}
            onClick={() => select(id)}
            className={cn('space-y-2 rounded-lg border bg-card p-3 [overflow-wrap:anywhere]',
              focus === id ? 'border-primary ring-1 ring-inset ring-primary' : 'border-border')}>
            {chips.length > 0 && <div className="flex flex-wrap gap-1" title={chips.join(' · ')}>
              {chips.slice(0,4).map(label => <span key={label} className="max-w-full truncate rounded bg-secondary px-1.5 py-0.5 font-medium">{label}</span>)}
              {chips.length > 4 && <span>+{chips.length-4}</span>}
            </div>}
            <button type="button" className="block text-left font-medium hover:underline" aria-pressed={selected === id}
              onClick={e => { e.stopPropagation(); if (selected === id) clear(); else select(id) }}>{t(a.do)}</button>
            {a.where && <p className="text-xs text-muted-foreground">{t(a.where)}</p>}
            {reason && <p className="truncate text-xs text-muted-foreground" title={t(reason)}>AI 제안 이유: {t(reason)}</p>}
            {hasPictures && (elsewhere ? <button className="rounded bg-secondary px-2 py-1 text-xs hover:underline"
              onClick={() => setWidth(elsewhere[0])}>{elsewhere[1]}({elsewhere[0]}px){here ? '에서 위치 보기' : '에만 있음'}</button>
              : visible?.length === 0 ? <span className="inline-block rounded bg-secondary px-2 py-1 text-xs text-muted-foreground">초기 화면에 접혀 있음</span>
              : data && !shot?.actions[id] && <p className="text-xs text-muted-foreground">사진에서 위치를 찾지 못함</p>)}
            <div className="flex flex-wrap items-center gap-2">
              <div role="group" aria-label={`${t(a.do)} 표시`} className="flex flex-wrap rounded-md border border-border p-0.5">
                {Object.entries({ keep: '남김', hide: '숨겨도 됨', drop: '빼도 됨' }).map(([key, label]) =>
                  <button key={key} disabled={working} aria-pressed={mark === key} onClick={() => save({ [id]: key })}
                    className={cn('rounded px-2 py-1 text-xs', mark === key ? cn('font-semibold', tones[key]) : 'text-muted-foreground hover:bg-secondary')}>
                    {label}</button>)}
              </div>
              {original && changed(a) && <button disabled={working} onClick={() => save({ [id]: original[id] })}
                className="rounded bg-primary/10 px-2 py-1 text-xs text-primary hover:underline">수정됨 (AI: {names[original[id]]}) · 되돌리기</button>}
            </div>
            {shared.length > 0 && <button disabled={working} className="text-left text-xs text-primary hover:underline"
              onClick={() => save(Object.fromEntries(shared.flat().map(other => [other.id, mark])))}>
              다른 {shared.length}개 화면의 같은 컨트롤에도 ‘{names[mark]}’ 적용</button>}
          </article>
        })}
      </div>
    </div>
    <p className="border-t border-border pt-3 text-muted-foreground">약관·동의 문구와 링크 — 항상 남김</p>
  </section>
}
