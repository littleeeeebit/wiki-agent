import { useEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { Btn } from '@/components/Modal'
import { RatioTabs } from '@/components/UiRatio'
import type { Found } from '@/lib/uiDiff'
import type { Live } from '@/lib/uiLive'
import { cn } from '@/lib/utils'

const VIEWPORT = 900   // the frame's height in the app's own pixels, before it is scaled to the card
// `tool/main/ui_candidates.py` MOVES: the directions a picked element's variants take.
const MOVES: Record<string, string> = { quieter: '차분하게', bolder: '과감하게', distill: '덜어내기', typeset: '조판 다듬기' }

// `tool/main/ui_variants.py`: the element picked on the running screen, and its variants once made.
export type Element = { tag: string; selector: string; text: string; html: string }
export type Variants = { element: Element; move: string; text: string; shown: number | null
  items: { k: number; commit: string; summary: string; label?: string }[] }

/** Before, and the running screen at the same width, scaled to the card; an element picked on it, and its
 * variants. */
export function LiveView({ live, width, setWidth, size, before, onStop, variants, making, working, act, t, onMenu }: {
  live: Live; width: number; setWidth: (w: number) => void; before: ReactNode; onStop: () => void
  size?: [number, number]   // a window its host sizes: that size, not the width tabs
  variants?: Variants | null; making: boolean; working: boolean; act: (tail: string, body?: unknown) => void
  t: (s: string) => string
  onMenu?: (found: Found, at: { x: number; y: number }) => void   // a right-click in the frame, at this page's place
}) {
  const frame = useRef<HTMLIFrameElement>(null)
  const [picking, setPicking] = useState(false)
  const [element, setElement] = useState<Element | null>(null)
  const [move, setMove] = useState('quieter')
  const [note, setNote] = useState('')
  const menu = useRef(onMenu)
  useEffect(() => { menu.current = onMenu })
  useEffect(() => {
    const heard = (e: MessageEvent) => {
      const at = frame.current
      if (!at || e.source !== at.contentWindow) return
      const { tag, selector, text, html, run, x, y } = e.data ?? {}
      if (e.data?.type === 'ui-picked') { setElement({ tag, selector, text, html }); setPicking(false) }
      if (e.data?.type === 'ui-menu' && menu.current) {
        // The frame is scaled to the card: its own client place times the scale, from the frame's corner.
        const box = at.getBoundingClientRect(), scale = box.width / at.offsetWidth
        menu.current({ tag, selector, text, html, run: run?.count >= 3 ? run : null },
          { x: box.left + x * scale, y: box.top + y * scale })
      }
    }
    window.addEventListener('message', heard)
    return () => window.removeEventListener('message', heard)
  }, [])
  const pick = (on: boolean) => { frame.current?.contentWindow?.postMessage({ type: 'ui-pick', on }, '*'); setPicking(on) }
  const say = { starting: '개발 서버를 띄우는 중…', ready: '실시간 — 요청을 보내면 고치는 대로 바로 바뀐다',
    refused: '이 앱은 다른 화면 안에 띄우는 것을 막는다 — 사진으로 본다', failed: `띄우지 못했다 — ${live.detail ?? ''}`,
    off: '' }[live.state]
  const ready = (variants?.items.length ?? 0) >= 3
  return <div className="mt-2 rounded-md border border-primary/40 p-2">
    <div className="flex flex-wrap items-center gap-2">
      <span role="status" className={cn(live.state === 'failed' ? 'text-destructive' : 'text-muted-foreground')}>{say}</span>
      {live.state === 'ready' && !variants && !making && <Btn className="ml-auto" disabled={working}
        title="화면에서 바꿀 요소 하나를 누른다" onClick={() => pick(!picking)}>{picking ? '고르기 취소' : '요소 고르기'}</Btn>}
      <Btn tone="ghost" className={cn(!(live.state === 'ready' && !variants && !making) && 'ml-auto')} onClick={onStop}>실시간 끄기</Btn>
    </div>
    {picking && <p className="mt-1 text-faint">실시간 화면에서 바꿀 요소를 누른다.</p>}
    {element && !variants && !making && <div className="mt-2 rounded-md border border-border p-2">
      <div>고른 요소 — <span className="font-mono text-[11.5px]">&lt;{element.tag}&gt; {element.selector}</span>
        {element.text && <span className="text-muted-foreground"> · {element.text.slice(0, 60)}</span>}</div>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <select aria-label="변형 방향" className="h-7 rounded-md border border-border bg-background px-2" value={move}
          onChange={(e) => setMove(e.target.value)}>
          {Object.entries(MOVES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select>
        <input aria-label="덧붙일 말" placeholder="덧붙일 말 (비워 둬도 된다)" value={note} onChange={(e) => setNote(e.target.value)}
          className="h-7 min-w-[16rem] flex-1 rounded-md border border-border bg-background px-2" />
        <Btn tone="primary" disabled={working} onClick={() => { act('variants', { element, move, text: note }); setElement(null); setNote('') }}>
          변형 3개 만들기</Btn>
        <Btn tone="ghost" onClick={() => setElement(null)}>지우기</Btn>
      </div>
    </div>}
    {(variants || making) && <div className="mt-2 rounded-md border border-border p-2">
      <div>{variants ? <>변형 · {MOVES[variants.move] ?? variants.move} · <span className="font-mono text-[11.5px]">
        &lt;{variants.element.tag}&gt; {variants.element.selector}</span></> : '변형'}</div>
      {!ready && <p role="status" className="mt-1 text-muted-foreground">변형 만드는 중 ({variants?.items.length ?? 0}/3)…</p>}
      {ready && variants && <>
        <div role="tablist" aria-label="변형" className="mt-2 flex flex-wrap gap-1">
          {variants.items.map((v) => <button key={v.k} type="button" role="tab" aria-label={`변형 ${v.k}`}
            aria-selected={v.k === variants.shown}
            disabled={working} onClick={() => act(`variants/${v.k}`)}
            className={cn('rounded-md border px-2 py-1 text-[11.5px]',
              v.k === variants.shown ? 'border-primary bg-primary/10' : 'border-border hover:bg-secondary')}>{v.k}</button>)}
        </div>
        {variants.shown && (({ label, summary }) => label
          ? <div className="mt-1"><div>{t(label)}</div><details className="text-muted-foreground">
            <summary className="cursor-pointer text-[11.5px]">자세히</summary><p className="mt-1">{t(summary)}</p></details></div>
          : <p className="mt-1">{t(summary)}</p>)(variants.items[variants.shown - 1])}
        <div className="mt-2 flex flex-wrap gap-2">
          <Btn tone="primary" disabled={working || !variants.shown}
            onClick={() => act(`variants/${variants.shown}/accept`)}>이 변형 채택</Btn>
          <Btn tone="ghost" disabled={working} onClick={() => act('variants/discard')}>그만두기</Btn>
        </div>
      </>}
    </div>}
    {live.state === 'ready' && live.url && <>
      {!size && <RatioTabs width={width} setWidth={setWidth} />}
      <div className="mt-2 grid grid-cols-2 gap-2">
        <div>{before}</div>
        <Frame url={live.url} width={size?.[0] ?? width} height={size?.[1] ?? VIEWPORT} frame={frame} />
      </div>
    </>}
  </div>
}

function Frame({ url, width, height, frame }: {
  url: string; width: number; height: number; frame: RefObject<HTMLIFrameElement | null>
}) {
  const box = useRef<HTMLDivElement>(null)
  const [scale, setScale] = useState(0)
  useEffect(() => {
    const el = box.current
    if (!el) return
    const seen = new ResizeObserver(() => setScale(el.clientWidth / width))
    seen.observe(el)
    return () => seen.disconnect()
  }, [width])
  return <figure className="m-0">
    <div ref={box} className="relative overflow-hidden rounded-md border border-border bg-background"
      style={{ height: height * scale }}>
      {/* Another origin, so its scripts never reach this page; the sandbox also keeps it from navigating it. */}
      <iframe ref={frame} src={url} title={`실시간 화면 · ${width}px`} sandbox="allow-scripts allow-same-origin allow-forms"
        className="absolute left-0 top-0 border-0"
        style={{ width, height, transform: `scale(${scale})`, transformOrigin: '0 0' }} />
    </div>
    <figcaption className="mt-1 text-[12px] text-muted-foreground">실시간 · {width}px{height !== VIEWPORT && ` × ${height}px`}</figcaption>
  </figure>
}
