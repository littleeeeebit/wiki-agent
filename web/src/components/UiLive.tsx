import { useEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { Btn } from '@/components/Modal'
import { Menu, entry } from '@/components/UiCompare'
import { ProblemNote, Progress, Seg, Spinner, card, heading } from '@/components/UiKit'
import type { Found } from '@/lib/uiDiff'
import type { Live } from '@/lib/uiLive'
import { frameSize } from '@/components/UiRatio'
import { cn } from '@/lib/utils'

// `tool/main/ui_candidates.py` MOVES: the directions a picked element's variants take.
const MOVES: Record<string, string> = { quieter: '차분하게', bolder: '과감하게', distill: '덜어내기', typeset: '조판 다듬기',
  move: '자리 옮기기' }

// `tool/main/ui_variants.py`: the element picked on the running screen, and its variants once made; `count` 3 or
// more: `selector` finds the whole run of like elements it sits in.
export type Element = { tag: string; selector: string; text: string; html: string; count?: number }
export type Variants = { element: Element; move: string; text: string; shown: number | null; screen?: string
  items: { k: number; commit?: string; mockup?: string; summary: string; label?: string }[] }

/** The running screen beside before: right-click an element in it for three variants of it, or to put it in the
 * next round's request; the variants show in the frame as each is picked, and one is accepted as the next round. */
export function LiveView({ live, width, size, before, variants, making, working, act, t, onRequest, next }: {
  live: Live; width: number; before: ReactNode
  size?: [number, number]   // a window its host sizes: that size, not the width tabs
  variants?: Variants | null; making: boolean; working: boolean; act: (tail: string, body?: unknown) => void
  t: (s: string) => string
  onRequest?: (found: Found) => void   // a right-clicked element put in the next round's request
  next: number   // the round an accepted variant becomes
}) {
  const frame = useRef<HTMLIFrameElement>(null)
  const [element, setElement] = useState<(Found & { whole?: boolean }) | null>(null)
  const [menu, setMenu] = useState<{ found: Found; at: { x: number; y: number } } | null>(null)
  useEffect(() => {
    const heard = (e: MessageEvent) => {
      const at = frame.current
      if (!at || e.source !== at.contentWindow || e.data?.type !== 'ui-menu') return
      const { tag, selector, text, html, run, x, y } = e.data
      // The frame is scaled to the card: its own client place times the scale, from the frame's corner.
      const box = at.getBoundingClientRect(), scale = box.width / at.offsetWidth
      setMenu({ found: { tag, selector, text, html, run: run?.count >= 3 ? run : null },
        at: { x: box.left + x * scale, y: box.top + y * scale } })
    }
    window.addEventListener('message', heard)
    return () => window.removeEventListener('message', heard)
  }, [])
  if (live.state === 'refused' || live.state === 'failed') return <div role="alert"
    className="min-w-0 rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-[12.5px] text-destructive">
    {live.state === 'refused' ? '이 앱은 다른 화면 안에 띄우는 것을 막는다 — 그림으로 고친다'
      : <ProblemNote problems={[`띄우지 못했다 — ${live.detail ?? ''}`]} />}</div>
  const busy = !!variants || making
  const phone = (size?.[0] ?? width) < 800
  // Narrow, the panels go under the two pictures; wide, they stand beside them.
  return <div className={cn('grid items-start gap-4', phone ? 'grid-cols-[160px_minmax(0,320px)] @4xl:grid-cols-[160px_320px_minmax(0,1fr)]'
    : 'grid-cols-[minmax(0,1fr)_minmax(0,2.4fr)] @4xl:grid-cols-[minmax(0,0.8fr)_minmax(0,2.2fr)_minmax(300px,1.3fr)]')}>
    <div className="min-w-0"><div className="mb-1 text-muted-foreground">전 (참고)</div>{before}</div>
    <div className="min-w-0"><div className="mb-1 text-muted-foreground">실시간 화면</div>
      {live.state === 'ready' && live.url
        ? <Frame url={live.url} width={frameSize(width, size)[0]} height={frameSize(width, size)[1]} frame={frame} />
        : <div className="flex h-96 items-center justify-center gap-2 rounded-md border border-border bg-gradient-to-br from-secondary to-background text-muted-foreground">
          <Spinner />개발 서버 띄우는 중</div>}</div>
    <div className="col-span-2 min-w-0 space-y-3 @4xl:col-span-1">
      <VariantPanel element={element} setElement={setElement} variants={variants} making={making}
        working={working} act={act} t={t} next={next} />
    </div>
    {menu && <Menu at={menu.at} found={menu.found} close={() => setMenu(null)} items={[
      ...(!busy && menu.found.run ? [entry('이 목록 전체를 세 가지로', `${menu.found.run.count}행`,
        () => setElement({ ...menu.found, whole: true }))] : []),
      ...(!busy ? [entry(menu.found.run ? '이 행만 세 가지로' : '이 요소를 세 가지로', '', () => setElement(menu.found))] : []),
      ...(onRequest ? [entry('다음 회차 요청에 넣기', '', () => onRequest(menu.found))] : [])]} />}
  </div>
}

export function Frame({ url, width, height, frame, name, sandbox = 'allow-scripts allow-same-origin allow-forms', fluid, title }: {
  name?: string; fluid?: boolean; title?: string
  url: string; width: number; height: number; frame: RefObject<HTMLIFrameElement | null>; sandbox?: string
}) {
  const box = useRef<HTMLDivElement>(null)
  const [scale, setScale] = useState(0)
  useEffect(() => {
    const el = box.current
    if (!el || fluid) return
    const seen = new ResizeObserver(() => setScale(el.clientWidth / width))
    seen.observe(el)
    return () => seen.disconnect()
  }, [width, fluid])
  return <figure className="m-0">
    <div ref={box} className="relative overflow-hidden rounded-md border border-border bg-background"
      style={fluid ? { height: 'var(--preview-height)' } : { aspectRatio: `${width} / ${height}` }}>
      {/* Another origin, so its scripts never reach this page; the sandbox also keeps it from navigating it. */}
      <iframe ref={frame} name={name} src={url} title={title ?? `실시간 화면 · ${width}px`} sandbox={sandbox}
        className="absolute left-0 top-0 border-0"
        style={fluid ? { width: '100%', height: '100%' } : { width, height, transform: `scale(${scale})`, transformOrigin: '0 0' }} />
    </div>
  </figure>
}

export type VariantElement = Found & { whole?: boolean }

export function VariantPanel({ element, setElement, variants, making, working, act, t, next }: {
  element: VariantElement | null; setElement: (v: VariantElement | null) => void; variants?: Variants | null
  making: boolean; working: boolean; act: (tail: string, body?: unknown) => void; t: (s: string) => string; next: number
}) {
  const [move, setMove] = useState('quieter')
  const [note, setNote] = useState('')
  const ready = (variants?.items.length ?? 0) >= 3
  const busy = !!variants || making
  const picked = variants?.element ?? element
  const count = variants ? variants.element.count ?? 0 : element?.whole ? element.run?.count ?? 0 : 0
  return <>
      <div className={cn(card, 'flex items-center gap-3')}>
        <div className="min-w-0 flex-1"><div className="text-faint">선택 대상</div>
          <div className="mt-0.5 truncate font-semibold">{!picked ? '실시간 화면에서 요소를 우클릭'
            : count >= 3 ? `목록 전체 (같은 모양 ${count}행)` : `<${picked.tag}> ${picked.text.slice(0, 40)}`}</div></div>
        {element && !busy && <Btn tone="ghost" onClick={() => setElement(null)}>다시 고르기</Btn>}
      </div>
      {element && !busy && <div className={cn(card, 'space-y-3')}>
        <div className={heading}>변형 방향</div>
        <Seg label="변형 방향" value={move} onChange={setMove} options={Object.entries(MOVES)} />
        <input aria-label="덧붙일 말" placeholder="덧붙일 말 (선택)" value={note} onChange={(e) => setNote(e.target.value)}
          className="w-full rounded-md border border-input bg-background px-2 py-1.5" />
        <div className="flex justify-end"><Btn tone="primary" disabled={working} onClick={() => {
          const { tag, selector, text, html, run, whole } = element
          act('variants', { element: whole && run ? { tag, selector: run.selector, text, html, count: run.count }
            : { tag, selector, text, html }, move, text: note }); setElement(null); setNote('')
        }}>세 가지 만들기</Btn></div>
      </div>}
      {busy && <div className={cn(card, 'space-y-3 border-primary/50')}>
        <div className={heading}>변형 3개{variants && ` · ${MOVES[variants.move] ?? variants.move}`}</div>
        {!ready ? <Progress rows={[1, 2, 3].map((k) => ({ label: `변형 ${k}`,
          state: k <= (variants?.items.length ?? 0) ? 'done' : k === (variants?.items.length ?? 0) + 1 ? 'now' : 'wait' }))} />
          : <div role="tablist" aria-label="변형" className="grid grid-cols-3 gap-2">
            {variants!.items.map((v) => <button key={v.k} type="button" role="tab" aria-selected={v.k === variants!.shown}
              disabled={working} onClick={() => act(`variants/${v.k}`)} title={t(v.summary)}
              className={cn('min-w-0 rounded-md border p-2.5 text-left', v.k === variants!.shown
                ? 'border-primary bg-primary/10' : 'border-border hover:bg-secondary')}>
              <div className="font-semibold">{v.k}</div><div className="mt-1 line-clamp-3">{t(v.label || v.summary)}</div></button>)}
          </div>}
        <div className="flex items-center gap-2">
          <Btn tone="ghost" disabled={working || !variants} onClick={() => act('variants/discard')}>그만두기</Btn>
          <span className="grow" />
          {ready && <Btn tone="primary" disabled={working || !variants!.shown}
            onClick={() => act(`variants/${variants!.shown}/accept`)}>{variants!.shown ?? ''}번으로 {next}회차 확정</Btn>}
        </div>
      </div>}
  </>
}
