import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Btn } from '@/components/Modal'
import { ScreenLayers } from '@/components/UiScreens'
import { Said, letter, named, site, viewOf, type Composition, type Item } from '@/components/UiCandidates'
import type { Run, Screen } from '@/components/UiImprove'
import { ProblemNote, Progress, RatioSeg, Seg, ShotButton, Spinner, card, clock, heading, useGrace, useNow, type Shot } from '@/components/UiKit'
import { PC, frameSize } from '@/components/UiRatio'
import { useChanged, useImage, type Found, type Measurement, type Target } from '@/lib/uiDiff'
import { complete } from '@/lib/uiLive'
import { useOverlayLabels } from '@/lib/overlay'
import { cn } from '@/lib/utils'

type Finding = { tier: string; widths: number[]; label?: string; what: string }

export function measured(diff: Measurement) {
  if (!diff || diff === 'error') return diff === null ? '재는 중' : '잴 수 없음'
  const flip = diff.themeFlip === 'dark-to-light' ? ' · 라이트 전환' : diff.themeFlip ? ' · 다크 전환' : ''
  return `${diff.structural}%${flip}`
}

export function diffTitle(diff: Measurement) {
  if (!diff || diff === 'error') return measured(diff)
  const flip = diff.themeFlip === 'dark-to-light' ? ' · 다크 → 라이트 전환' : diff.themeFlip ? ' · 라이트 → 다크 전환' : ''
  return `구조 변화 ${diff.structural}% · 색상 변화 ${diff.colorShift}%${flip}`
}

/** The widths a picture's floor findings break at, smallest first. */
export const broken = (findings: Finding[] = []) =>
  [...new Set(findings.filter((f) => f.tier === 'floor').flatMap((f) => f.widths))].sort((a, b) => a - b)

export function CraftNotes({ findings = [] }: { findings?: Finding[] }) {
  const notes = findings.filter((f) => f.tier !== 'floor')
  return notes.length ? <details className="text-wait">
    <summary className="cursor-pointer">디자인 검토 {notes.length}건</summary>
    <ul className="mt-1 space-y-1 text-left [overflow-wrap:anywhere]">{notes.map((f, i) =>
      <li key={i}>{f.widths.join(' · ')}px · {f.label || f.what}</li>)}</ul>
  </details> : null
}

/** Show only the selected screen. A control present in the HTML can still fail the opener check. */
export function reach(run: Run, screen: Screen, view: ReturnType<typeof viewOf>) {
  const marks = run.candidates?.marks ?? {}
  const kept = (screen.composition?.actions ?? []).filter(a => marks[a.id] !== 'drop')
  const f = view?.fates
  if (!f || view?.findings?.some(finding => finding.rule === 'missing-keep-actions')) return
  return { all: kept.length, reached: kept.filter(a => !f.dropped.includes(a.do)).length,
    hidden: kept.filter(a => f.folded.includes(a.do)).length }
}

function coverage(screen: Screen, shots?: Record<string, string>) {
  const widths = Object.keys(shots ?? {}).filter(w => shots?.[w]).sort((a, b) => +b - +a)
  if (!widths.length) return <span className="text-muted-foreground">검사 기록 없음</span>
  const sizes = screen.size ? screen.size.join(' × ') + 'px' : widths.map(w => `${w}px`).join(' · ')
  return <span title={sizes}>{!screen.size && widths.length > 2 ? `${widths.length}개 폭` : sizes} 검사 완료</span>
}

/** How a candidate's request is coming along: the code turn, then the shots and the kept check. */
export function Making({ item, since }: { item: Item; since?: number }) {
  const now = useNow(since !== undefined)
  const studio = item.studio
  if (studio && (item.state === 'queued' || item.state === 'built')) {
    const { stage, screens_done = 0, screens_total = 1 } = studio
    const current = ['keystone', 'polish', 'fanout', 'gate'].indexOf(stage === 'repair' ? 'gate' : stage)
    const labels = [studio.waiting ? '앞 후보 대표 화면 확정 대기' : '디자인 시스템 · 대표 화면 제작', '초안 검사 · 필요한 부분 보정',
      '화면별 전개' + (stage === 'fanout' ? ` (${screens_done}/${screens_total})` : ''),
      stage === 'repair' ? '일관성 · 바닥 기준 자동 보정 중' : '일관성 · 품질 검사 및 마무리']
    return <Progress rows={labels.map((label, i) => ({ label,
      state: studio.waiting ? 'wait' as const : i === current ? 'now' as const : i < current || stage === 'done' ? 'done' as const : 'wait' as const,
      time: !studio.waiting && i === current && since !== undefined ? clock(Math.max(0, now - since)) : undefined,
    })).filter((_, i) => i !== 2 || screens_total > 1)} />
  }
  const coding = ['queued', 'revise', 'repair', 'restore', 'rebuild', 'variants', 'sync_system'].includes(item.state)
  return <Progress rows={[
    { label: item.state === 'repair' ? `다시 고치기 (${item.repairs}번째)` : '목업 HTML 작성 중', state: coding ? 'now' : 'done',
      time: coding && since !== undefined ? clock(Math.max(0, now - since)) : undefined },
    { label: '1920·375 미리보기 렌더링 중', state: coding ? 'wait' : 'now' }]} />
}

const ROWS = ['바뀐 정도', '뺀 것', '접은 것', '폭 검사', '할 수 있는 일']

/** The compare stage: the screen now and every candidate in columns on one grid, every row lined up across them —
 * the picture, then how much it changed, what it left out, the widths it broke and the actions it reaches. */
export function Compare({ run, screens, open, working, go, drop, more, mix, compose, korean, sync, queued }: {
  sync: (id: number, screen: string) => void; queued?: (i: Item) => boolean
  compose: (body: Composition) => void
  run: Run; screens: Screen[]; open: boolean; working: boolean
  go: (id: number) => void; drop: (id: number) => void; more: () => void; korean: boolean
  mix: (ids: [number, number]) => void   // one more candidate, built from these two
}) {
  const image = useImage()
  const c = run.candidates!
  const [width, setWidth] = useState(PC)
  const [at, setAt] = useState(0)
  const screen = screens[Math.min(at, screens.length - 1)]
  const items = c.items.filter((i) => i.state !== 'dropped')
  const built = items.filter((i) => i.state === 'done')
  const [report, setReport] = useState(false)
  const found = screens.flatMap(s => s.findings)
  const labels = screens.map(s => s.name)
  for (const i of items) {
    labels.push(i.concept?.name ?? '', i.label || i.concept?.label || '', i.concept?.analogy_domain ?? '', i.summary ?? '')
    if (report) for (const n of i.answers ?? []) {
      const f = found[n - 1]
      if (f) labels.push(f.label || f.what)
    }
  }
  const t = useOverlayLabels(labels, korean)
  const many = screens.length > 1
  const hasMockups = (i?: Item) => !!i && complete(i, screens)
  const mockups = built.filter(hasMockups)
  const [choices, setChoices] = useState<Record<string, number>>({})
  const [mobile, setMobile] = useState<Record<string, number>>({})
  const [anchor, setAnchor] = useState<number>()
  const [custom, setCustom] = useState(false)
  const [notes, setNotes] = useState<Record<string, string>>({})
  const defaultId = mockups[0]?.id ?? built[0]?.id
  const choice = (id: number) => built.find((i) => i.id === id)?.id ?? defaultId
  const desktop = Object.fromEntries(screens.map(({ name }) => [name, choice(choices[name])]))
  const handset = Object.fromEntries(screens.map(({ name, size }) => [name, size ? desktop[name] : choice(mobile[name])]))
  const phones = Object.fromEntries(Object.entries(handset).filter(([name, id]) => id !== desktop[name]))
  const picks = width === PC ? desktop : handset
  const picked = built.find((i) => i.id === picks[screen.name])
  const canCustomize = mockups.length > 1 && hasMockups(picked)
  if (custom && !canCustomize) setCustom(false)
  const ids = [...Object.values(desktop), ...screens.filter((s) => !s.size).map((s) => handset[s.name])]
  const mixed = new Set(ids).size > 1
  const count = (id: number) => ids.filter((v) => v === id).length
  const majority = mockups.reduce((a, b) => count(b.id) > count(a.id) ? b : a, mockups[0])
  const system = mockups.find((i) => i.id === anchor)?.id ?? majority?.id
  const options: [number, string][] = mockups.map((i) => [i.id, `후보 ${letter(i.id)}`])
  const all = (id: number) => Object.fromEntries(screens.map((s) => [s.name, id]))
  const select = (id: number, every = false) => {
    const legacy = !hasMockups(built.find((i) => i.id === id)) || !hasMockups(picked)
    if (legacy || width === PC || screen.size) setChoices(legacy || every ? all(id) : { ...desktop, [screen.name]: id })
    if (legacy || (width !== PC && !screen.size)) setMobile(legacy || every ? all(id) : { ...handset, [screen.name]: id })
    if (legacy) setCustom(false)
  }
  const memo = Object.fromEntries(Object.entries(notes).filter(([, v]) => v.trim()))
  const invalid = !mixed && picked?.id === system && !Object.keys(memo).length
  const [hold, toast] = useGrace()
  const after = (i: Item) => viewOf(i, screen.name, screens[0].name)
  const hasBefore = !run.oneshot || Boolean(screen.shots && Object.keys(screen.shots).length)
  const before = hasBefore ? image(screen.shots[String(width)]) : undefined
  const shares = useChanged(hasBefore ? items.map((i) => [before, image(after(i)?.shots?.[String(width)])]) : [])
  const group: Shot[] = [
    ...(hasBefore ? [{ title: `지금 · ${t(screen.name)}`, shots: screen.shots }] : []),
    ...items.map((i) => ({ title: `후보 ${letter(i.id)} · ${t(named(i))}`, shots: after(i)?.shots ?? {} }))]
  const shotOffset = hasBefore ? 1 : 0
  const [fw, fh] = frameSize(width, screen.size)
  const phone = !screen.size && fw < 768
  const total = screen.composition?.actions?.length ?? 0
  const nowBroken = broken(screen.findings)
  const cell = (label: string, value: ReactNode) => <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 border-t border-border py-2">
    <span className="shrink-0 text-muted-foreground">{label}</span><div className="ml-auto min-w-0 text-right">{value}</div></div>
  const widthLink = (w: number, index: number, shots: Record<string, string>) => !shots[w] ? <span key={w}>{w}px</span>
    : <ShotButton key={w} width={w} index={index}
    group={group.map((g, k) => k === index ? { ...g, shots } : g)} link={`${w}px`} className="text-destructive" />
  // Each column a subgrid over the same ten rows (four heading rows, five figures, the buttons), so a long line in
  // one column pushes that row down in all of them.
  const rows = hasBefore ? ROWS : ROWS.slice(1)
  const span = hasBefore ? (many ? 'row-span-11' : 'row-span-10') : (many ? 'row-span-10' : 'row-span-9')
  const column = (key: string, selected: boolean, children: ReactNode) => <section key={key}
    className={cn(card, span, 'grid min-w-0 grid-rows-subgrid gap-y-0 [&>*:nth-child(-n+4)]:pb-2',
      selected && 'border-primary ring-1 ring-primary')}>{children}</section>
  return <>
    <div className="flex flex-wrap items-center gap-2">
      {!screen.size && <RatioSeg width={width} setWidth={setWidth} />}
      {!screen.size && canCustomize && open && <span className="text-muted-foreground">
        PC {letter(desktop[screen.name])} · 휴대폰 {letter(handset[screen.name])}
      </span>}
      {many && <ScreenLayers screens={screens} screen={screen} select={s => setAt(screens.indexOf(s))} t={t}
        label={name => picks[name] ? `${t(name)} · ${letter(picks[name])}` : t(name)} />}
      {many && open && mockups.length > 1 && mockups.map((i) => <Btn key={i.id} disabled={working} onClick={() => {
        select(i.id, true); setAnchor(undefined); setCustom(false); setNotes({})
      }}>전체 {letter(i.id)}</Btn>)}
    </div>
    <div className={cn('grid grid-cols-1 gap-4 @2xl:grid-cols-2', hasBefore && '@6xl:grid-cols-3')}>
      {hasBefore && column('now', false, <>
        <div className="flex min-w-0 items-start gap-2"><h3 className={cn(heading, 'min-w-0 flex-1 break-words')}>지금</h3>
          <span className="rounded bg-secondary px-1.5 text-[11.5px] text-muted-foreground">전</span></div>
        <div className="text-muted-foreground">{t(screen.name)}</div>
        <div className="font-mono text-[11.5px] text-faint">{run.base && `기준 커밋 ${run.base.slice(0, 10)}`}</div>
        <ShotButton group={group} index={0} width={width} size={screen.size} />
        {cell(ROWS[0], <span className="text-muted-foreground">기준 화면</span>)}{cell(ROWS[1], '—')}{cell(ROWS[2], '—')}
        {cell(ROWS[3], nowBroken.length ? <span className="text-destructive">✗ {nowBroken.map((w) => widthLink(w, 0, screen.shots))
          .flatMap((l, k) => k ? [' · ', l] : [l])}</span> : coverage(screen, screen.shots))}
        {cell(ROWS[4], `${total}개 기준 기록`)}
        {many && cell('화면 일관성', '—')}
        <div />
      </>)}
      {items.map((i, k) => {
        const view = after(i)
        const references = i.concept?.references ?? []
        const done = i.state === 'done'
        const widths = broken(view?.findings)
        const review = i.problems?.length || i.consistency?.issues.length || view?.findings?.length
        const shared = screens.filter(s => !s.size && (!s.surface || s.surface === 'app') &&
          (i.consistency?.shell_screens?.includes(s.name) ?? true))
        const r = reach(run, screen, view)
        const fates = view?.fates
        const listed = (names: string[], extra = '') => names.length || extra
          ? <span title={names.map(t).join(', ')}>{names.length} · {[...names.map(t), extra].filter(Boolean).join(', ')}</span> : '0'
        return column(String(i.id), open && done && picked?.id === i.id, <>
          <div className="flex min-w-0 items-start gap-2"><h3 className={cn(heading, 'min-w-0 flex-1 break-words [overflow-wrap:anywhere]')}>후보 {letter(i.id)} · {t(named(i))}</h3>
            {done ? widths.length ? <span className="rounded bg-destructive/15 px-1.5 text-[11.5px] text-destructive">{widths[0]}px 주의</span>
              : review ? <span className="rounded bg-wait/15 px-1.5 text-[11.5px] text-wait">검토 필요</span>
              : <span className="rounded bg-added/15 px-1.5 text-[11.5px] text-added">생성 완료</span>
              : <span className="flex items-center gap-1.5 text-[11.5px] text-muted-foreground"><Spinner />만드는 중</span>}</div>
          <div className="min-w-0"><Said line={t(i.label || i.concept?.label || '')} more={[i.summary ? t(i.summary) : '']} /></div>
          <div className="min-w-0"><div className="truncate text-muted-foreground">{references.length
            ? `참고: ${references.map((x) => site(x.url)).join(' · ')}`
            : i.concept?.analogy_domain ? `원리 구성 · ${t(i.concept.analogy_domain)}` : i.concept ? '원리 기반 구성' : ''}</div>
            {done && !!i.problems?.length && <ProblemNote problems={i.problems} className="text-destructive" />}
          </div>
          {done && !view && c.progressive ? <p className="self-center text-center text-muted-foreground">아직 만들지 않은 화면입니다.</p>
            : done ? <ShotButton group={group} index={k + shotOffset} width={width} size={screen.size} />
            : <div style={{ aspectRatio: `${fw} / ${fh}` }} className={cn('flex w-full min-w-0 flex-col overflow-y-auto overflow-x-hidden rounded-md bg-gradient-to-br from-secondary to-background px-4 py-3', phone && 'mx-auto max-w-[280px]')}>
              <div className="my-auto min-w-0 space-y-2">
                <Making item={i} since={run.live?.since} />
                {i.state === 'repair' && !!i.problems?.length && <ProblemNote problems={i.problems} className="text-[12px] text-wait" />}
              </div></div>}
          {done && (view || !c.progressive) ? <>
            {hasBefore && cell(ROWS[0], <span title={diffTitle(shares[k])} className="flex items-center gap-2"><span className="h-1.5 w-20 overflow-hidden rounded bg-secondary">
              <span className="block h-full bg-primary" style={{ width: `${shares[k] && shares[k] !== 'error' ? shares[k].structural : 0}%` }} /></span>{measured(shares[k])}</span>)}
            {cell(ROWS[1], fates ? listed(fates.dropped, fates.lines ? `설명 ${fates.lines}줄` : '') : '—')}
            {cell(ROWS[2], fates ? listed(fates.folded) : '—')}
            {cell(ROWS[3], <>{widths.length ? <span className="text-destructive">✗ {widths.map((w) => widthLink(w, k + shotOffset, view?.shots ?? {}))
              .flatMap((l, n) => n ? [' · ', l] : [l])}</span> : coverage(screen, view?.shots)}
              <CraftNotes findings={view?.findings} /></>)}
            {cell(ROWS[4], r?.all ? <span className={r.reached === r.all ? 'text-added' : 'text-destructive'}>
              {r.reached === r.all ? '✓' : '✗'} {r.reached}/{r.all} 닿음{r.hidden ? ` (접힘 ${r.hidden}개)` : ''}</span> : total && !r ? '확인 필요' : '—')}
          </> : rows.map((label) => <div key={label}>{cell(label, <span className="text-faint">—</span>)}</div>)}
          {many && cell('화면 일관성', !i.consistency ? '—' : i.consistency.issues.length
            ? <details>
              <summary className="cursor-pointer text-wait">⚠ 불일치 {i.consistency.issues.length}건</summary>
              <ul className="mt-2 space-y-1 text-left [overflow-wrap:anywhere]">{i.consistency.issues.map((x, index) =>
                <li key={index}>{x.severity === 'critical' ? '수정 필요' : '경고'} · {t(x.screen)} · {x.width}px · {x.kind} · {x.detail}</li>)}</ul>
              {open && hasMockups(i) && !run.stale && !i.variants && (!shared.length || shared.includes(screen)) &&
                <Btn disabled={working || queued?.(i)} className="mt-2" onClick={() => sync(i.id, screen.name)}>
                  {t(screen.name)} 기준으로 다른 화면 {screens.length - 1}개 전체 맞추기</Btn>}
            </details> : <span className="text-muted-foreground">확인된 불일치 없음</span>)}
          <div className="flex flex-wrap items-center gap-2 pt-3">{open && done && <>
            {picked?.id === i.id ? <span className="rounded-md border border-primary bg-primary/10 px-2.5 py-1 font-medium text-primary">{many ? '이 화면 선택됨' : '선택됨'}</span>
              : <Btn disabled={working} onClick={() => select(i.id)}>{letter(i.id)} 선택</Btn>}
            <Btn tone="ghost" disabled={working || queued?.(i)} onClick={() => hold(`후보 ${letter(i.id)} 버림`, () => drop(i.id))}>버리기</Btn>
          </>}</div>
        </>)
      })}
    </div>
    {open && <div className={cn(card, 'flex flex-wrap items-center gap-3')}>
      <Btn disabled={working} onClick={more}>다른 구성 하나 더</Btn>
      {picked?.commit && !hasMockups(picked) && built.filter((o) => o.commit && !hasMockups(o) && o.id !== picked.id).map((o) => <Btn key={o.id} disabled={working} onClick={() => mix([picked.id, o.id])}>
        {letter(picked.id)} + {letter(o.id)} 섞기</Btn>)}
      {canCustomize && <Btn disabled={working} onClick={() => {
        setCustom(!custom)
        if (!custom) setAnchor(system)
      }}>{mockups.map((i) => letter(i.id)).join(' + ')} 맞춤 조합</Btn>}
      <span className="grow" />
      {picked && (mixed || custom) ? <>
        <div className="w-full">{screens.map(({ name }) => phones[name]
          ? `${t(name)}(PC ${letter(desktop[name])} · 휴대폰 ${letter(phones[name])})`
          : `${t(name)}(${letter(desktop[name])})`).join(' · ')}</div>
        {custom ? <>
          {many && Object.keys(memo).length > 0 && <div className="w-full text-muted-foreground">
            작성된 메모 · {Object.keys(memo).map(t).join(', ')}</div>}
          스타일·셸 기준 <Seg label="스타일·셸 기준" value={system} options={options} onChange={setAnchor} />
          레이아웃·구성 기준 <Seg label="레이아웃·구성 기준" value={picked.id} options={options} onChange={select} />
          <label className="w-full">{t(screen.name)} · 가져올 부분 메모 (선택)
            <input className="mt-1 w-full rounded-md border border-input bg-background px-3 py-2" maxLength={600}
              placeholder="헤더와 필터는 A, 본문 카드 배치는 B" value={notes[screen.name] ?? ''}
              onChange={(e) => setNotes({ ...notes, [screen.name]: e.target.value })} /></label>
          {invalid && <span>기준을 다르게 선택하거나 가져올 부분을 적어 주세요.</span>}
        </> : <>화면 간 일관성 기준(색·글꼴·내비 셸)
          <Seg label="화면 간 일관성 기준" value={system} options={options} onChange={setAnchor} /></>}
        <Btn tone="primary" disabled={working || invalid || !system || ids.some((id) => !mockups.some((i) => i.id === id))}
          onClick={() => compose({ screens: desktop, ...(Object.keys(phones).length ? { phones } : {}), system, ...(custom ? { notes: memo } : {}) })}>
          선택 조합으로 합치고 일관성 맞추기 →</Btn>
      </> : picked && <Btn tone="primary" disabled={working} onClick={() => go(picked.id)}>
        후보 {letter(picked.id)} ({t(named(picked))}) 열기 →</Btn>}
    </div>}
    {built.length > 0 && <details className={card} onToggle={e => setReport(e.currentTarget.open)}>
      <summary className="cursor-pointer text-muted-foreground">고친 발견 · 바뀐 파일 · 커밋</summary>
      <div className="mt-2 space-y-3">{built.map((i) => <div key={i.id}>
        <div className="font-semibold">후보 {letter(i.id)} · {t(named(i))}</div>
        {i.summary && <p className="mt-1 text-muted-foreground">{t(i.summary)}</p>}
        {!!i.answers?.length && <ul className="mt-1 list-disc pl-5">{i.answers.map((n) => found[n - 1] &&
          <li key={n}>{t(found[n - 1].label || found[n - 1].what)}</li>)}</ul>}
        {!!i.structural?.length && <p className="mt-1 text-wait">구조 변경 — {i.structural.join(', ')}</p>}
        {!!i.files?.length && <p className="mt-1 font-mono text-[11.5px] text-faint">{i.files.join(' · ')}</p>}
        {i.commit && <p className="mt-1 font-mono text-[11.5px] text-faint">{i.branch} · {i.commit.slice(0, 10)}</p>}
      </div>)}</div>
    </details>}
    {toast}
  </>
}

type Entry = [ReactNode, ReactNode, () => void]
/** One of a `Menu`'s items: its label, a faint hint at its right, and what it does. */
export const entry = (label: ReactNode, hint: ReactNode, run: () => void): Entry => [label, hint, run]

/** A right-click's menu: what was found under it, and what can be done with it, kept inside the window. */
export function Menu({ at, found, items, close }: {
  at: { x: number; y: number }; found?: Found | null   // undefined while the server is still looking
  items: Entry[]; close: () => void
}) {
  const item = 'flex w-full items-center justify-between gap-4 whitespace-nowrap rounded px-2.5 py-1.5 text-left hover:bg-secondary'
  // A click near the right or bottom edge opens the menu leftward or upward of it.
  const place = { left: Math.max(0, Math.min(at.x, window.innerWidth - 320)), top: Math.max(0, Math.min(at.y, window.innerHeight - 160)) }
  return <>
    <div className="fixed inset-0 z-40" onClick={close} onContextMenu={(e) => { e.preventDefault(); close() }} />
    <div role="menu" aria-label="우클릭 메뉴" style={place}
      className="fixed z-50 min-w-80 rounded-md border border-border bg-popover p-1 text-[12.5px] shadow-lg">
      <div className="truncate border-b border-border px-2.5 py-1.5 text-[11px] text-faint">
        {found ? <>우클릭 · &lt;{found.tag}&gt; {found.text.slice(0, 40)}</>
          : found === undefined ? '요소 찾는 중…' : '이 자리에서 요소를 찾지 못했다'}</div>
      {items.map(([label, hint, run], n) => <button key={n} type="button" role="menuitem" className={item}
        onClick={() => { run(); close() }}>{label}{hint && <span className="text-faint">{hint}</span>}</button>)}
    </div>
  </>
}

/** The request's right-clicked elements, each with its own line. */
export function TargetRows({ targets, setTargets, working, many = false, t, onScreen }: {
  targets: Target[]; setTargets: (t: Target[]) => void; working: boolean
  many?: boolean; t?: (s: string) => string; onScreen?: (name: string) => void
}) {
  const lastRef = useRef<HTMLInputElement>(null)
  const prevLen = useRef(targets.length)
  useEffect(() => {
    if (targets.length > prevLen.current) lastRef.current?.focus()
    prevLen.current = targets.length
  }, [targets.length])
  return <ol className="space-y-1">{targets.map((x, n) => <li key={n} className="flex items-center gap-2">
    <span className="shrink-0 rounded bg-destructive px-1.5 py-0.5 text-[11px] font-semibold text-white"
      title={`${x.screen ? `${t ? t(x.screen) : x.screen} · ` : ''}<${x.tag}> ${x.text.slice(0, 40)}`}>{x.whole ? `목록 · ${x.whole}개` : '요소'}</span>
    {many && x.screen && <button type="button" onClick={() => onScreen?.(x.screen!)}
      title={`${t ? t(x.screen) : x.screen} 화면으로 이동`}
      className="shrink-0 rounded border border-border bg-secondary px-1.5 py-0.5 text-[11px] text-foreground hover:border-primary/60 hover:bg-primary/10">
      [{t ? t(x.screen) : x.screen}]</button>}
    <input ref={n === targets.length - 1 ? lastRef : undefined} value={x.note} disabled={working} aria-label={`우클릭 ${n + 1} 요청`}
      placeholder={`<${x.tag}> ${x.text.slice(0, 24)} — 어떻게 바꿀지`}
      onChange={(e) => setTargets(targets.map((y, k) => k === n ? { ...y, note: e.target.value } : y))}
      className="min-w-0 flex-1 rounded-md border border-input bg-background px-2 py-1.5" />
    <Btn tone="ghost" aria-label={`우클릭 ${n + 1} 빼기`} disabled={working} onClick={() => setTargets(targets.filter((_, k) => k !== n))}>✕</Btn>
  </li>)}</ol>
}
