import { useState } from 'react'
import { Btn } from '@/components/Modal'
import { STATE, named, viewOf, type Candidates, type Fates, type Item } from '@/components/UiCandidates'
import { RATIOS, PC } from '@/components/UiRatio'
import { useChanged, useImage, type Found, type Target } from '@/lib/uiDiff'
import { cn } from '@/lib/utils'

type Screen = { name: string; path: string; shots: Record<string, string>; size?: [number, number] }

const box = 'not-prose rounded-md border border-border bg-card p-3 text-[12.5px]'

/** A `useChanged` share as read: still measuring, unmeasurable (a picture missing or broken), or the percentage. */
const measured = (share: number | null) => share === null ? '재는 중' : Number.isNaN(share) ? '잴 수 없음' : `${share}%`

/** How much a candidate changed and what it left out: the card's front, in compare and in refine. */
export function Stats({ share, fates, apart, t }: {
  share: number | null; fates?: Fates; apart?: number | null; t: (s: string) => string
}) {
  const listed = (names: string[]) => names.length ? ` · ${names.map(t).join(', ')}` : ''
  return <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-[12px] text-muted-foreground">
    <dt>바뀐 정도</dt><dd className="flex items-center gap-2">
      <span className="h-1.5 w-24 overflow-hidden rounded bg-secondary"><span className="block h-full bg-primary"
        style={{ width: `${share || 0}%` }} /></span>
      <b className="text-foreground">{measured(share)}</b></dd>
    {fates && <>
      <dt>뺀 것</dt><dd><b className="text-foreground">{fates.dropped.length}</b>{listed(fates.dropped)}
        {fates.lines > 0 && ` · 글 ${fates.lines}줄`}</dd>
      <dt>한 단계 안으로</dt><dd><b className="text-foreground">{fates.folded.length}</b>{listed(fates.folded)}</dd>
    </>}
    {apart !== undefined && <><dt>다른 후보와 다른 정도</dt>
      <dd><b className="text-foreground">{measured(apart)}</b></dd></>}
  </dl>
}

/** The compare stage: the screen now and every candidate side by side at PC or phone, each with its front and the
 * button that opens it to refine. */
export function Compare({ candidates, screens, open, working, go, drop, t }: {
  candidates: Candidates; screens: Screen[]; open: boolean; working: boolean
  go: (id: number) => void; drop: (id: number) => void; t: (s: string) => string
}) {
  const image = useImage()
  const [width, setWidth] = useState(PC)
  const [at, setAt] = useState(0)
  const screen = screens[Math.min(at, screens.length - 1)]
  const items = candidates.items.filter((i) => i.state !== 'dropped')
  const after = (i: Item) => viewOf(i, screen.name, screens[0].name)
  const before = image(screen.shots[String(width)])
  const built = items.filter((i) => i.state === 'done')
  const pairs: [string | undefined, string | undefined][] = items.map((i) => [before, image(after(i)?.shots?.[String(width)])])
  if (built.length === 2) pairs.push(built.map((i) => image(after(i)?.shots?.[String(width)])) as [string, string])
  const shares = useChanged(pairs)
  const shot = (src: string | undefined, alt: string) => src
    ? <img src={src} alt={alt} loading="lazy" className="block max-h-[640px] w-full rounded-md border border-border bg-background object-contain object-top" />
    : <p className="text-faint">찍은 그림이 없다</p>
  const tab = (on: boolean, label: string, onClick: () => void) => <button key={label} type="button" role="tab"
    aria-selected={on} onClick={onClick} className={cn('rounded-md border px-2.5 py-1 text-[12px]',
      on ? 'border-primary bg-primary/10' : 'border-border hover:bg-secondary')}>{label}</button>
  return <section aria-label="후보 비교" className={box}>
    <h3 className="font-heading text-[14px] font-semibold">어느 쪽으로 갈까?</h3>
    <p className="mt-1 text-muted-foreground">같은 목적을 서로 다른 구성으로 풀었다. 고른 후보를 크게 열어 우클릭·핀·요청으로 다듬는다.</p>
    <div className="mt-2 flex flex-wrap items-center gap-2">
      {!screen.size && <div role="tablist" aria-label="화면비" className="flex gap-1">
        {RATIOS.map(([w, label]) => tab(w === width, label, () => setWidth(w)))}</div>}
      {screens.length > 1 && <div role="tablist" aria-label="고른 화면" className="flex flex-wrap gap-1">
        {screens.map((s, i) => tab(s === screen, t(s.name), () => setAt(i)))}</div>}
    </div>
    <div className={cn('mt-3 grid gap-4', width === PC ? 'grid-cols-[repeat(auto-fit,minmax(260px,1fr))]'
      : 'grid-cols-[repeat(auto-fill,minmax(200px,260px))]')}>
      <section aria-label="지금" className="min-w-0 opacity-90">
        <h4 className="font-heading text-[13px] font-semibold">지금 <span className="font-normal text-faint">· 전</span></h4>
        <p className="mb-2 min-h-8 text-muted-foreground">{t(screen.name)}</p>
        {shot(before, `${screen.name} 전`)}
      </section>
      {items.map((i, k) => {
        const view = after(i)
        return <section key={i.id} aria-label={`후보 ${i.id}`} className="min-w-0">
          <h4 className="font-heading text-[13px] font-semibold">후보 {i.id} · {t(named(i))}</h4>
          <p className="mb-2 min-h-8 text-muted-foreground">{t(i.label || i.concept?.label || '')}</p>
          {i.state !== 'done' ? <p role="status" className="text-muted-foreground">{STATE[i.state]}…</p> : <>
            {shot(image(view?.shots?.[String(width)]), `후보 ${i.id} 후`)}
            <Stats share={shares[k]} fates={view?.fates} t={t}
              apart={built.length === 2 && built.includes(i) ? shares[items.length] : undefined} />
            {open && <div className="mt-2 flex flex-wrap gap-2">
              <Btn tone="primary" disabled={working} onClick={() => go(i.id)}>후보 {i.id}로 가기</Btn>
              <Btn tone="ghost" disabled={working} onClick={() => drop(i.id)}>버리기</Btn>
            </div>}
          </>}
        </section>
      })}
    </div>
  </section>
}

/** What a right-click offers: the element's whole run when it has one, the element alone, or a pin in its place. */
export function TargetMenu({ at, found, onTarget, onPin, close }: {
  at: { x: number; y: number }; found?: Found | null   // undefined while the server is still looking
  onTarget: (whole: boolean) => void; onPin?: () => void; close: () => void
}) {
  const item = 'flex w-full justify-between gap-3 rounded px-2.5 py-1.5 text-left hover:bg-secondary'
  // Kept inside the window: a click near the right or bottom edge opens the menu leftward or upward of it.
  const place = { left: Math.max(0, Math.min(at.x, window.innerWidth - 280)), top: Math.max(0, Math.min(at.y, window.innerHeight - 150)) }
  return <>
    <div className="fixed inset-0 z-40" onClick={close} onContextMenu={(e) => { e.preventDefault(); close() }} />
    <div role="menu" aria-label="우클릭 메뉴" style={place}
      className="fixed z-50 min-w-60 rounded-md border border-border bg-popover p-1 text-[12.5px] shadow-lg">
      <div className="border-b border-border px-2.5 py-1.5 text-[11px] text-faint">
        {found ? <>우클릭 · &lt;{found.tag}&gt; {found.text.slice(0, 40)}</>
          : found === undefined ? '요소 찾는 중…' : '이 자리에서 요소를 찾지 못했다'}</div>
      {found?.run && <button type="button" role="menuitem" className={item} onClick={() => onTarget(true)}>
        이 목록 전체 고치기 <span className="text-faint">같은 모양 {found.run.count}개 함께</span></button>}
      {found && <button type="button" role="menuitem" className={item} onClick={() => onTarget(false)}>
        {found.run ? '이 요소만 고치기' : '이 요소 고치기'}</button>}
      {onPin && <button type="button" role="menuitem" className={item} onClick={onPin}>여기에 핀 찍기</button>}
    </div>
  </>
}

/** The request's right-clicked elements, each with its own line. */
export function TargetRows({ targets, setTargets, working }: {
  targets: Target[]; setTargets: (t: Target[]) => void; working: boolean
}) {
  return <ol className="space-y-1">{targets.map((x, n) => <li key={n} className="flex items-center gap-2">
    <span className="shrink-0 rounded bg-destructive px-1.5 py-0.5 text-[11px] font-semibold text-white">
      {x.whole ? `목록 전체 · ${x.whole}개` : '요소'}</span>
    <span className="max-w-48 shrink-0 truncate font-mono text-[11.5px] text-faint" title={x.selector}>
      {x.screen && `${x.screen} · `}&lt;{x.tag}&gt; {x.text.slice(0, 30)}</span>
    <input value={x.note} disabled={working} aria-label={`우클릭 ${n + 1} 요청`} placeholder="이것을 어떻게 바꿀지"
      onChange={(e) => setTargets(targets.map((y, k) => k === n ? { ...y, note: e.target.value } : y))}
      className="min-w-0 flex-1 rounded-md border border-input bg-background px-2 py-1" />
    <Btn disabled={working} onClick={() => setTargets(targets.filter((_, k) => k !== n))}>빼기</Btn>
  </li>)}</ol>
}
