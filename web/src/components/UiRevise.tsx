import { useContext, useState, type MouseEvent, type ReactNode } from 'react'
import { Btn } from '@/components/Modal'
import { PictureRoot } from '@/lib/picture'

// `tool/main/ui_candidates.py`'s `revise`: a person's request on a finished candidate, as text and numbered pins on
// its before or after pictures; a pin's place is a fraction of the picture, so it holds at any size.
// `screen`: which picked screen's picture, when several were picked together.
export type Pin = { side: 'before' | 'after'; width: number; x: number; y: number; note: string; screen?: string }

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
export function RevisionForm({ pins, setPins, working, onSend, rows, extra = false, next, many }: {
  pins: Pin[]; setPins: (pins: Pin[]) => void; working: boolean; onSend: (text: string, scope: 'current' | 'all', deep: boolean) => void
  rows?: ReactNode; extra?: boolean   // the right-clicked elements' rows, and whether there are any
  next: number   // the round this request makes
  many: boolean
}) {
  const [text, setText] = useState('')
  const [scope, setScope] = useState<'current' | 'all'>('current')
  const [deep, setDeep] = useState(false)
  return <div className="space-y-3">
    <div className="font-heading text-[13.5px] font-semibold">{next}회차 요청</div>
    {rows}
    {many && <label className="block">범위 <select value={scope} disabled={working} onChange={(e) => setScope(e.target.value as 'current' | 'all')}>
      <option value="current">이 화면만</option><option value="all">모든 화면 함께</option></select></label>}
    <label className="block">깊이 <select value={String(deep)} disabled={working} onChange={(e) => setDeep(e.target.value === 'true')}>
      <option value="false">빠른 다듬기</option><option value="true">깊게 다시 짜기</option></select></label>
    {pins.length > 0 && <ol className="space-y-1">{pins.map((p, n) => <li key={n} className="flex items-center gap-2">
      <span title={`${p.screen ? `${p.screen} · ` : ''}${p.side === 'before' ? '전' : '후'} · ${p.width}px`}
        className="flex size-6 shrink-0 items-center justify-center rounded-full border-2 border-white bg-destructive text-[11.5px] font-bold text-white">{n + 1}</span>
      <input value={p.note} disabled={working} aria-label={`핀 ${n + 1} 메모`} placeholder="이 자리에서 바꿀 것"
        onChange={(e) => setPins(pins.map((q, k) => k === n ? { ...q, note: e.target.value } : q))}
        className="min-w-0 flex-1 rounded-md border border-input bg-background px-2 py-1.5" />
      <Btn tone="ghost" aria-label={`핀 ${n + 1} 빼기`} disabled={working} onClick={() => setPins(pins.filter((_, k) => k !== n))}>✕</Btn>
    </li>)}</ol>}
    <label className="block text-muted-foreground">전체 요청 (선택)
      <textarea value={text} rows={3} disabled={working} onChange={(e) => setText(e.target.value)}
        className="mt-1 w-full resize-y rounded-md border border-input bg-background p-2 text-foreground" /></label>
    <div className="flex justify-end"><Btn tone="primary" disabled={working || (!text.trim() && !pins.length && !extra)}
      onClick={() => { onSend(text, scope, deep); setText('') }}>{next}회차 만들기</Btn></div>
  </div>
}
