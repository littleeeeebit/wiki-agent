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
    <figcaption className="mt-1 text-[12px] text-muted-foreground">{alt}</figcaption>
  </figure>
}

/** The pins' notes, the request's text and the button that sends them as the candidate's next round. */
export function RevisionForm({ pins, setPins, working, onSend, rows, extra = false }: {
  pins: Pin[]; setPins: (pins: Pin[]) => void; working: boolean; onSend: (text: string) => void
  rows?: ReactNode; extra?: boolean   // the right-clicked elements' rows, and whether there are any
}) {
  const [text, setText] = useState('')
  return <div className="mt-3 space-y-2 rounded-md border border-border p-3">
    <div className="font-heading text-[12.5px] font-semibold">요청 보내기</div>
    <p className="text-muted-foreground">후 그림의 요소를 우클릭하면 그 요소(목록이면 목록 전체)가 대상이 되고, 그림을 누르면 번호 핀이
      찍힌다. 하나마다 한 줄, 아래에 전체 요청을 적는다.</p>
    {rows}
    {pins.length > 0 && <ol className="space-y-1">{pins.map((p, n) => <li key={n} className="flex items-center gap-2">
      <span className="min-w-24 max-w-48 shrink-0 truncate font-mono text-[11.5px] text-faint" title={p.screen}>{n + 1} · {p.screen && `${p.screen} · `}
        {p.side === 'before' ? '전' : '후'} · {p.width}</span>
      <input value={p.note} disabled={working} aria-label={`핀 ${n + 1} 메모`} placeholder="이 자리에서 바꿀 것"
        onChange={(e) => setPins(pins.map((q, k) => k === n ? { ...q, note: e.target.value } : q))}
        className="min-w-0 flex-1 rounded-md border border-input bg-background px-2 py-1" />
      <Btn disabled={working} onClick={() => setPins(pins.filter((_, k) => k !== n))}>빼기</Btn>
    </li>)}</ol>}
    <textarea value={text} rows={2} disabled={working} aria-label="전체 요청" placeholder="전체 요청 (핀만으로 충분하면 비워 둔다)"
      onChange={(e) => setText(e.target.value)}
      className="w-full resize-y rounded-md border border-input bg-background p-2" />
    <Btn tone="primary" disabled={working || (!text.trim() && !pins.length && !extra)}
      onClick={() => { onSend(text); setText('') }}>다음 회차 만들기</Btn>
  </div>
}
