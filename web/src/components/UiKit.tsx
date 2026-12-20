import { useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Btn } from '@/components/Modal'
import { RATIOS, frameSize } from '@/components/UiRatio'
import { PictureRoot } from '@/lib/picture'
import { cn } from '@/lib/utils'

// The `[화면 개선]` tab's parts every stage shares: the step bar, the run's own line, a segmented switch, a list of
// steps with their times, and pictures that open large when clicked.

export const card = 'not-prose rounded-lg border border-border bg-card p-4 text-[12.5px]'
export const heading = 'font-heading text-[13.5px] font-semibold'

/** Keep the cause visible and the complete command output available without expanding the layout. */
export function ProblemNote({ problems, className }: { problems: string[]; className?: string }) {
  const normalized = problems.join('\n').replace(/\r\n?/g, '\n').trim()
  if (!normalized) return null
  const [head, ...rest] = normalized.split('\n')
  const log = rest.join('\n').trim()
  return <div className={cn('min-w-0 break-words [overflow-wrap:anywhere]', className)}>
    <p className="font-semibold">{head}</p>
    {log && <details className="mt-1.5 min-w-0">
      <summary className="cursor-pointer select-none text-muted-foreground hover:text-foreground">출력 보기</summary>
      <pre className="mt-1 max-h-48 overflow-auto rounded border border-border/60 bg-background/60 p-2 whitespace-pre-wrap break-words [overflow-wrap:anywhere] font-mono text-[11px] leading-snug text-muted-foreground">{log}</pre>
    </details>}
  </div>
}

/** Now, in epoch seconds, ticking every second while `on`. */
export function useNow(on = true): number {
  const [now, setNow] = useState(() => Date.now() / 1000)
  useEffect(() => {
    if (!on) return
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => window.clearInterval(timer)
  }, [on])
  return now
}

/** `m:ss` of a span in seconds. */
export const clock = (seconds: number) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`

export const STEPS = ['화면', '방향', '후보', '다듬기', '적용']

/** The five stages, each a column under a rule: done and current rules lit, the current one bold, and under each
 * name one line of where it stands. */
export function StepBar({ at, notes, steps = STEPS }: { at: number; notes: string[]; steps?: string[] }) {
  return <ol aria-label="단계" className="grid grid-cols-5 gap-2">
    {steps.map((s, i) => <li key={s} aria-current={i === at ? 'step' : undefined}
      className={cn('min-w-0 border-t-2 px-1 pt-2', i < at ? 'border-primary/60' : i === at ? 'border-primary' : 'border-border')}>
      <div className={cn('text-[12.5px]', i === at ? 'font-semibold text-foreground' : 'text-muted-foreground')}>{i + 1} {s}</div>
      <div className="truncate text-[11.5px] text-faint">{notes[i] ?? ''}</div>
    </li>)}
  </ol>
}

export function Spinner() {
  return <span aria-hidden="true"
    className="inline-block size-3 shrink-0 animate-spin rounded-full border-2 border-border border-t-primary motion-reduce:animate-none" />
}

/** The run's own line: what it is doing, for how long, on which model, and the one way out of it. */
export function RunBar({ moving, tone = 'plain', state, since, meta, id, children }: {
  moving: boolean; tone?: 'plain' | 'stop' | 'ok'; state: ReactNode; since?: number; meta?: ReactNode; id?: string
  children?: ReactNode
}) {
  const now = useNow(moving && since !== undefined)
  return <div className="not-prose flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border border-border bg-card px-4 py-2.5 text-[12.5px]">
    {moving && <Spinner />}
    <span role="status" className={cn('font-semibold', tone === 'stop' && 'text-destructive', tone === 'ok' && 'text-added')}>
      {tone === 'ok' && '✓ '}{state}</span>
    {moving && since !== undefined && <span className="rounded bg-secondary px-1.5 font-mono text-[11.5px] text-muted-foreground">
      {clock(Math.max(0, now - since))} 경과</span>}
    {meta && <span className="text-muted-foreground">{meta}</span>}
    <span className="ml-auto font-mono text-[11px] text-faint">{id}</span>
    {children}
  </div>
}

/** A row of mutually exclusive choices, the chosen one raised. */
export function Seg<T extends string | number>({ value, options, onChange, label }: {
  value: T; options: [T, ReactNode][]; onChange: (v: T) => void; label: string
}) {
  // Wraps whole options in a narrow column, never a word inside one.
  return <div role="tablist" aria-label={label} className="inline-flex flex-wrap rounded-md border border-border bg-background p-0.5">
    {options.map(([v, text]) => <button key={String(v)} type="button" role="tab" aria-selected={v === value}
      onClick={() => onChange(v)} className={cn('whitespace-nowrap rounded px-2.5 py-1 text-[12px]',
        v === value ? 'bg-secondary font-medium text-foreground shadow-sm' : 'text-muted-foreground hover:text-foreground')}>
      {text}</button>)}
  </div>
}

/** PC and phone as a `Seg`, each with its width. */
export function RatioSeg({ width, setWidth }: { width: number; setWidth: (w: number) => void }) {
  return <Seg label="화면비" value={width} onChange={setWidth} options={RATIOS.map(([w, name]) => [w, `${name} · ${w}`])} />
}

export type Step = { label: ReactNode; state: 'done' | 'now' | 'wait'; time?: string }

/** Steps in order: a check for each done, a ring for the one running, a hollow dot for each waiting. */
export function Progress({ rows }: { rows: Step[] }) {
  return <ol className="divide-y divide-border">
    {rows.map((r, i) => <li key={i} className="flex items-center gap-2.5 py-2">
      <span aria-hidden="true" className={cn('flex size-4 shrink-0 items-center justify-center rounded-full border-2 text-[10px]',
        r.state === 'done' ? 'border-added bg-added text-background' : r.state === 'now' ? 'border-primary' : 'border-border')}>
        {r.state === 'done' && '✓'}</span>
      <span className={cn('min-w-0 flex-1', r.state === 'wait' && 'text-faint')}>{r.label}
        <span className="sr-only"> — {r.state === 'done' ? '끝' : r.state === 'now' ? '진행 중' : '대기'}</span></span>
      {r.time && <span className="shrink-0 font-mono text-[11.5px] text-faint">{r.time}</span>}
    </li>)}
  </ol>
}

/** A picture of the run as the lightbox holds it: by width when it has both, PC and phone. */
export type Shot = { title: string; sub?: string; shots: Record<string, string | undefined> }

const url = (repo: string, path: string) => `/api/image?${new URLSearchParams({ repo, path })}`

/** A picture that is its own control: a click opens the group large, at this width, from this one. With `link`,
 * the control is that text instead of the picture, as a broken width's note opens its picture. */
export function ShotButton({ group, index, width, size, className, children, link }: {
  group: Shot[]; index: number; width: number; size?: [number, number]; className?: string; children?: ReactNode; link?: ReactNode
}) {
  const repo = useContext(PictureRoot)
  const [open, setOpen] = useState(false)
  const [fw, fh] = frameSize(width, size)
  const phone = !size && fw < 768
  const aspect = { aspectRatio: `${fw} / ${fh}` }
  const one = group[index]
  const src = one?.shots[String(width)] ?? Object.values(one?.shots ?? {}).find(Boolean)
  if (!repo || !src) return link ? <span>{link}</span>
    : <div style={aspect} className={cn('flex w-full min-w-0 flex-col overflow-y-auto overflow-x-hidden rounded-md bg-secondary p-4 text-center text-faint', phone && 'mx-auto max-w-[280px]', className)}>
      <div className="my-auto min-w-0 break-words [overflow-wrap:anywhere]">{children ?? '찍은 그림이 없다'}</div></div>
  return <>
    {link ? <button type="button" onClick={() => setOpen(true)} className={cn('underline underline-offset-2 hover:text-foreground', className)}>
      {link}</button>
      : <button type="button" aria-label={`${one.title}${one.sub ? ` · ${one.sub}` : ''} — 크게 보기`} onClick={() => setOpen(true)}
        style={aspect} className={cn('flex w-full items-start cursor-zoom-in overflow-hidden rounded-md border border-border bg-background hover:border-primary/60 focus-visible:outline-2 focus-visible:outline-primary', phone && 'mx-auto max-w-[280px]', className)}>
        <img src={url(repo, src)} alt="" loading="lazy" className="block h-auto w-full" />
      </button>}
    {open && createPortal(<Lightbox repo={repo} group={group} start={index} width={width} close={() => setOpen(false)} />,
      document.body)}
  </>
}

/** The group large: PC and phone switch inside, arrows move between the pictures, Esc or a click outside closes. */
function Lightbox({ repo, group, start, width, close }: {
  repo: string; group: Shot[]; start: number; width: number; close: () => void
}) {
  const box = useRef<HTMLDialogElement>(null)
  const opener = useRef<Element | null>(null)
  const [at, setAt] = useState(start)
  const [w, setW] = useState(width)
  const one = group[at]
  // PC and phone by name, then any other width the group carries (a broken one), by its number.
  const widths = Object.keys(one.shots).filter((k) => one.shots[k]).map(Number).sort((a, b) => b - a)
    .map((r): [number, string] => [r, RATIOS.find(([x]) => x === r)?.[1] ?? `${r}px`])
  // A picture without the width picked on the one before shows at its own first width, and says so.
  const seen = one.shots[String(w)] ? w : widths[0]?.[0] ?? w
  const src = one.shots[String(seen)]
  const step = (d: number) => setAt((n) => (n + d + group.length) % group.length)
  useEffect(() => {
    if (!box.current || box.current.open) return
    opener.current = document.activeElement
    box.current.showModal()
  }, [])
  return <dialog ref={box} aria-label={`${one.title} 크게 보기`} onCancel={(e) => e.stopPropagation()}
    onClose={(e) => { e.stopPropagation(); close(); (opener.current as HTMLElement | null)?.focus() }}
    onClick={(e) => { e.stopPropagation(); if (e.target === box.current) box.current.close() }}
    onKeyDown={(e) => { if (group.length > 1 && e.key === 'ArrowRight') step(1); if (group.length > 1 && e.key === 'ArrowLeft') step(-1) }}
    className="m-auto max-h-[96dvh] w-[min(1200px,96vw)] rounded-lg border border-border bg-card p-4 text-foreground backdrop:bg-black/75">
    <div className="flex flex-wrap items-center gap-3">
      <div className="min-w-0"><div className="font-heading text-[14px] font-semibold">{one.title}</div>
        {one.sub && <div className="text-[12px] text-muted-foreground">{one.sub}</div>}</div>
      <span className="grow" />
      {widths.length > 1 && <Seg label="화면비" value={seen} onChange={setW}
        options={widths.map(([r, name]) => [r, name.endsWith('px') ? name : `${name} · ${r}`])} />}
      {group.length > 1 && <span className="font-mono text-[11.5px] text-faint">{at + 1} / {group.length}</span>}
      <Btn autoFocus onClick={() => box.current?.close()}>닫기 (Esc)</Btn>
    </div>
    <div className="mt-3 flex items-center gap-2">
      {group.length > 1 && <Btn aria-label="이전 그림" onClick={() => step(-1)}>←</Btn>}
      <div className="flex max-h-[80dvh] min-w-0 flex-1 justify-center overflow-auto">
        {src && <img src={url(repo, src)} alt={`${one.title} · ${seen}px`} className="h-auto max-w-full" />}</div>
      {group.length > 1 && <Btn aria-label="다음 그림" onClick={() => step(1)}>→</Btn>}
    </div>
  </dialog>
}

/** A destructive action held for five seconds behind an undo toast: `[hold, toast]`; render `toast` once. Leaving
 * the view before the five seconds pass gives the action up, as an undo would. */
export function useGrace(): [(label: string, run: () => void) => void, ReactNode] {
  const [pending, setPending] = useState<{ label: string; run: () => void } | null>(null)
  useEffect(() => {
    if (!pending) return
    const timer = window.setTimeout(() => { pending.run(); setPending(null) }, 5000)
    return () => window.clearTimeout(timer)
  }, [pending])
  const toast = pending && createPortal(<div role="status"
    className="fixed bottom-5 left-1/2 z-50 flex -translate-x-1/2 items-center gap-3 rounded-lg border border-border bg-popover px-4 py-2.5 text-[12.5px] shadow-lg">
    <span>{pending.label} · 5초 뒤</span><Btn onClick={() => setPending(null)}>되돌리기</Btn></div>, document.body)
  return [(label, run) => setPending({ label, run }), toast]
}

/** A stage's heading and, when it needs one, a single line under it. */
export function Title({ text, line }: { text: ReactNode; line?: ReactNode }) {
  return <div>
    <h2 className="font-heading text-[19px] font-semibold tracking-tight">{text}</h2>
    {line && <p className="mt-1 text-muted-foreground">{line}</p>}
  </div>
}
