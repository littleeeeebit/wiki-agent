import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Btn } from '@/components/Modal'
import type { Live } from '@/lib/uiLive'
import { cn } from '@/lib/utils'

const VIEWPORT = 900   // the frame's height in the app's own pixels, before it is scaled to the card

/** Before, and the running screen at the same width, scaled to the card. */
export function LiveView({ live, widths, width, setWidth, before, onStop }: {
  live: Live; widths: number[]; width: number; setWidth: (w: number) => void; before: ReactNode; onStop: () => void
}) {
  const say = { starting: '개발 서버를 띄우는 중…', ready: '실시간 — 요청을 보내면 고치는 대로 바로 바뀐다',
    refused: '이 앱은 다른 화면 안에 띄우는 것을 막는다 — 사진으로 본다', failed: `띄우지 못했다 — ${live.detail ?? ''}`,
    off: '' }[live.state]
  return <div className="mt-2 rounded-md border border-primary/40 p-2">
    <div className="flex flex-wrap items-center gap-2">
      <span role="status" className={cn(live.state === 'failed' ? 'text-destructive' : 'text-muted-foreground')}>{say}</span>
      <Btn tone="ghost" className="ml-auto" onClick={onStop}>실시간 끄기</Btn>
    </div>
    {live.state === 'ready' && live.url && <>
      <div role="tablist" aria-label="실시간 화면 폭" className="mt-2 flex flex-wrap gap-1">
        {widths.map((w) => <button key={w} type="button" role="tab" aria-selected={w === width} onClick={() => setWidth(w)}
          className={cn('rounded-md border px-2 py-1 font-mono text-[11.5px]',
            w === width ? 'border-primary bg-primary/10' : 'border-border hover:bg-secondary')}>{w}</button>)}
      </div>
      <div className="mt-2 grid grid-cols-2 gap-2">
        <div>{before}</div>
        <Frame url={live.url} width={width} />
      </div>
    </>}
  </div>
}

function Frame({ url, width }: { url: string; width: number }) {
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
      style={{ height: VIEWPORT * scale }}>
      {/* Another origin, so its scripts never reach this page; the sandbox also keeps it from navigating it. */}
      <iframe src={url} title={`실시간 화면 · ${width}px`} sandbox="allow-scripts allow-same-origin allow-forms"
        className="absolute left-0 top-0 border-0"
        style={{ width, height: VIEWPORT, transform: `scale(${scale})`, transformOrigin: '0 0' }} />
    </div>
    <figcaption className="mt-1 text-[12px] text-muted-foreground">실시간 · {width}px</figcaption>
  </figure>
}
