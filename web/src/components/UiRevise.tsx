import { useContext, useEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react'
import { Btn } from '@/components/Modal'
import { PictureRoot } from '@/lib/picture'
import type { Act, Item, viewOf } from '@/components/UiCandidates'
import { entry, Making, Menu, TargetRows } from '@/components/UiCompare'
import type { Run, Screen } from '@/components/UiImprove'
import { ProblemNote, Seg, ShotButton } from '@/components/UiKit'
import { LiveView } from '@/components/UiLive'
import * as api from '@/lib/api'
import { targetOf, type Found, type Target } from '@/lib/uiDiff'
import { hasHtml, type Live, type Pin } from '@/lib/uiLive'

export type { Pin } from '@/lib/uiLive'

/** A shot the person pins by clicking on it; its pins show as numbered dots, numbered across the whole request. */
export function PinBoard({ src, alt, side, width, screen, pins, onPin, onMenu }: {
  src?: string; alt: string; side: Pin['side']; width: number; screen?: string; pins: Pin[]; onPin: (pin: Pin) => void
  onMenu?: (pin: Pin, at: { x: number; y: number }) => void   // a right-click: the pin it would make, and where
}) {
  const repo = useContext(PictureRoot)
  if (!src || !repo) return <span>{alt}</span>
  const placed = (e: MouseEvent<HTMLElement>): Pin => {
    const box = e.currentTarget.getBoundingClientRect()
    return { side, width, note: '', x: Math.min(1, Math.max(0, (e.clientX - box.left) / box.width)),
      y: Math.min(1, Math.max(0, (e.clientY - box.top) / box.height)), ...(screen ? { screen } : {}) }
  }
  return <figure className="m-0">
    <button type="button" aria-label={`${alt} — 눌러서 핀 찍기${onMenu ? ', 우클릭으로 요소 고치기' : ''}`}
      className="relative block w-full cursor-crosshair" onClick={(e) => onPin(placed(e))}
      onContextMenu={onMenu && ((e) => { e.preventDefault(); onMenu(placed(e), { x: e.clientX, y: e.clientY }) })}>
      <img src={`/api/image?${new URLSearchParams({ repo, path: src })}`} alt={alt}
        className="block w-full rounded-md border border-border bg-background" />
      {pins.map((p, n) => p.side === side && p.width === width && p.screen === screen &&
        <span key={n} aria-hidden="true" style={{ left: `${p.x * 100}%`, top: `${p.y * 100}%` }}
          className="absolute flex size-6 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full border-2 border-white bg-destructive text-[12px] font-bold text-white shadow">
          {n + 1}</span>)}
    </button>
  </figure>
}

/** The next round's request: the right-clicked elements' rows, each pin's note, the whole request, and the button
 * that sends them. */
export function RevisionForm({ pins, setPins, working, onSend, rows, extra = false, targetCount = 0, touchedScreens = 0, summary, onClear, onScreen, t, next, many, canSend = true }: {
  canSend?: boolean
  pins: Pin[]; setPins: (pins: Pin[]) => void; working: boolean
  onSend: (text: string, scope: 'current' | 'all', deep: boolean) => Promise<boolean> | boolean
  rows?: ReactNode; extra?: boolean   // the right-clicked elements' rows, and whether there are any
  targetCount?: number; touchedScreens?: number; summary?: string
  onClear?: () => void; onScreen?: (name: string, width: number) => void; t?: (s: string) => string
  next?: number   // omitted for feedback on the implementation
  many: boolean
}) {
  const [text, setText] = useState('')
  const [scope, setScope] = useState<'current' | 'all'>('current')
  const [deep, setDeep] = useState(false)
  const [sending, setSending] = useState(false)
  const sendingRef = useRef(false)
  const lastRef = useRef<HTMLInputElement>(null)
  const prevLen = useRef(pins.length)
  useEffect(() => {
    if (pins.length > prevLen.current) lastRef.current?.focus()
    prevLen.current = pins.length
  }, [pins.length])
  const count = targetCount || (extra ? 1 : 0)
  const totalItems = pins.length + count
  const hasItems = totalItems > 0
  const busy = working || sending
  const submitLabel = next === undefined ? '구현 수정 요청' : totalItems > 1 || touchedScreens > 1
    ? `${next}회차 일괄 수정`
    : scope === 'all' && many
      ? `${next}회차 전체 수정`
      : `${next}회차 수정 요청`
  const submit = async () => {
    if (sendingRef.current || working || (!text.trim() && !hasItems)) return
    sendingRef.current = true
    setSending(true)
    try {
      if (await onSend(text, scope, deep)) setText('')
    } finally {
      sendingRef.current = false
      setSending(false)
    }
  }
  return <div className="space-y-3">
    <div className="font-heading text-[13.5px] font-semibold">{next === undefined ? '구현에서 발견한 문제' : `${next}회차 요청`}</div>
    {summary && <div className="rounded-md bg-secondary/70 px-2.5 py-1.5 text-[12px] text-muted-foreground">{summary}</div>}
    {rows}
    {next !== undefined && many && <label className="block">범위 <select value={scope} disabled={busy} onChange={(e) => setScope(e.target.value as 'current' | 'all')}>
      <option value="current">{hasItems ? '핀·요청한 화면만' : '이 화면만'}</option><option value="all">모든 화면 함께</option></select></label>}
    {next !== undefined && <label className="block">깊이 <select value={String(deep)} disabled={busy} onChange={(e) => setDeep(e.target.value === 'true')}>
      <option value="false">빠른 다듬기</option><option value="true">깊게 다시 짜기</option></select></label>}
    {pins.length > 0 && <ol className="space-y-3">{pins.map((p, n) => <li key={n} className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-2">
      <span title={`${p.screen ? `${t ? t(p.screen) : p.screen} · ` : ''}${p.side === 'before' ? '전' : '후'} · ${p.width}px`}
        className="flex size-6 shrink-0 items-center justify-center rounded-full border-2 border-white bg-destructive text-[11.5px] font-bold text-white">{n + 1}</span>
      {many && p.screen && <button type="button" onClick={() => onScreen?.(p.screen!, p.width)}
        title={`${t ? t(p.screen) : p.screen} 화면으로 이동`}
        className="max-w-full justify-self-start truncate rounded border border-border bg-secondary px-1.5 py-0.5 text-[11px] text-foreground hover:border-primary/60 hover:bg-primary/10">
        [{t ? t(p.screen) : p.screen}{next === undefined && ` · ${p.width}px`}]</button>}
      <input ref={n === pins.length - 1 ? lastRef : undefined} value={p.note} disabled={busy} aria-label={`핀 ${n + 1} 메모`} placeholder="이 자리에서 바꿀 것"
        onChange={(e) => setPins(pins.map((q, k) => k === n ? { ...q, note: e.target.value } : q))}
        className={`min-w-0 rounded-md border border-input bg-background px-2 py-1.5 ${many && p.screen ? 'col-span-full row-start-2' : ''}`} />
      <Btn tone="ghost" aria-label={`핀 ${n + 1} 빼기`} disabled={busy} onClick={() => setPins(pins.filter((_, k) => k !== n))}>✕</Btn>
    </li>)}</ol>}
    <label className="block text-muted-foreground">전체 요청 (선택)
      <textarea value={text} rows={3} disabled={busy} onChange={(e) => setText(e.target.value)}
        className="mt-1 w-full resize-y rounded-md border border-input bg-background p-2 text-foreground" /></label>
    <div className="flex items-center justify-end gap-2">
      {hasItems && onClear && <Btn tone="ghost" disabled={busy} onClick={onClear}>모두 지우기</Btn>}
      <Btn tone="primary" disabled={!canSend || busy || (!text.trim() && (next === undefined ? !pins.some((p) => p.note.trim()) : !hasItems))}
        onClick={() => void submit()}>{submitLabel}</Btn>
    </div>
  </div>
}

/** Optional screenshot annotations share the studio's candidate, screen and round. */
export function Annotations({ run, item, screen, screens, view, width, working, editable, pin, live, onLive, select, act, t }: {
  run: Run; item: Item; screen: Screen; screens: Screen[]; view: ReturnType<typeof viewOf>; width: number
  working: boolean; editable: boolean; pin?: Pin; live?: Live; onLive: () => void
  select: (name: string) => void; act: Act; t: (s: string) => string
}) {
  const repo = useContext(PictureRoot)
  const [side, setSide] = useState<Pin['side']>('after')
  const [pins, setPins] = useState<Pin[]>(pin ? [pin] : [])
  const [targets, setTargets] = useState<Target[]>([])
  const [menu, setMenu] = useState<{ pin: Pin; at: { x: number; y: number }; found?: Found | null }>()
  const before = screen.shots?.[String(width)]
  const after = view?.shots?.[String(width)]
  const original = side === 'before' && before
  const many = screens.length > 1
  const next = item.rounds?.length ?? 0
  const target = (found: Found, whole: boolean) => setTargets([...targets, targetOf(found, whole, screen.name)])
  const menuOn = (pin: Pin, at: { x: number; y: number }) => {
    const query = new URLSearchParams({ path: after ?? '', x: String(pin.x), y: String(pin.y) })
    setMenu({ at, pin })
    void api.get(`/api/ui/runs/${run.id}/element?${query}`, repo ?? undefined)
      .then(res => res.ok ? res.json() as Promise<Found> : null).catch(() => null)
      .then(found => setMenu(m => m?.pin === pin ? { ...m, found } : m))
  }
  const framed = live && live.state !== 'refused' && live.state !== 'failed'
  return <>
    {live && <LiveView key={screen.name} live={live.url ? { ...live, url: new URL(screen.path, live.url).href } : live}
      width={width} size={screen.size} before={before && <ShotButton group={[{ title: t(screen.name), shots: screen.shots }]} index={0} width={width} />}
      variants={item.variants} making={item.state === 'variants'} working={working} t={t} next={next}
      act={(tail, body) => void act(tail, tail === 'variants' ? { ...(body as object), screen: screen.name } : body)}
      onRequest={editable ? found => target(found, !!found.run) : undefined} />}
    {!framed && item.state !== 'done' ? <section aria-label="시안 제작 상태" className="min-w-0 space-y-2">
      <Making item={item} since={run.live?.since} />
      {item.state === 'repair' && !!item.problems?.length && <ProblemNote problems={item.problems} className="text-wait" />}
    </section> : !framed && <>
      {editable && <div className="flex flex-wrap items-center gap-2 text-[13px]">
        {before && <Seg label="핀 위치" value={side} onChange={setSide} options={[['after', '시안'], ['before', '원본']]} />}
        <span className="grow text-muted-foreground">수정할 위치를 눌러 핀을 찍으세요.</span>
        {!hasHtml(item) && !live && <Btn disabled={working} onClick={onLive}>실시간 화면에서 고치기</Btn>}
      </div>}
      <div className="mx-auto max-h-[50dvh] overflow-auto" style={{ maxWidth: screen.size?.[0] ?? width }}>
        {editable ? <PinBoard src={original || after} alt={t(screen.name)} side={original ? 'before' : 'after'} width={width}
          screen={screen.name} pins={pins} onPin={p => setPins([...pins, p])} onMenu={original ? undefined : menuOn} />
          : <ShotButton group={[{ title: t(screen.name), shots: view?.shots ?? {} }]} index={0} width={width} size={screen.size} />}
      </div>
    </>}
    {editable && <RevisionForm pins={pins} setPins={setPins} working={working} next={next} many={many}
      extra={targets.length > 0} targetCount={targets.length} touchedScreens={new Set([...pins, ...targets].map(p => p.screen)).size}
      onClear={() => { setPins([]); setTargets([]) }} onScreen={select} t={t}
      rows={<TargetRows targets={targets} setTargets={setTargets} working={working} many={many} t={t} onScreen={select} />}
      onSend={(text, scope, deep) => act('revise', { text, pins, targets, screen: screen.name, scope, deep, round: item.rounds?.at(-1)?.n })} />}
    {menu && <Menu at={menu.at} found={menu.found} close={() => setMenu(undefined)} items={[
      ...(menu.found?.run ? [entry('이 목록 전체 고치기', `${menu.found.run.count}개 함께`, () => target(menu.found!, true))] : []),
      ...(menu.found ? [entry('이 요소 고치기', '', () => target(menu.found!, false))] : []),
      entry('여기에 핀 찍기', '', () => setPins([...pins, menu.pin]))]} />}
  </>
}
