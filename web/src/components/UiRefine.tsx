import { useContext, useRef, useState } from 'react'
import { Btn } from '@/components/Modal'
import { Said, asked, letter, named, viewOf, type Item } from '@/components/UiCandidates'
import { CraftNotes, Making, Menu, TargetRows, broken, diffTitle, entry, measured, reach } from '@/components/UiCompare'
import type { Run, Screen } from '@/components/UiImprove'
import { ProblemNote, RatioSeg, Seg, ShotButton, card, useGrace, type Shot } from '@/components/UiKit'
import { Frame, LiveView, VariantPanel, type VariantElement } from '@/components/UiLive'
import { PC, frameSize } from '@/components/UiRatio'
import { PinBoard, RevisionForm, type Pin } from '@/components/UiRevise'
import * as api from '@/lib/api'
import { PictureRoot } from '@/lib/picture'
import { targetOf, useChanged, useImage, type Found, type Target } from '@/lib/uiDiff'
import { useFrameMenu, type Live } from '@/lib/uiLive'
import { cn } from '@/lib/utils'

type Side = 'before' | 'after' | 'overlay' | 'mockup'

/** The refine stage: the one candidate picked, large, its rounds, the request built by right-clicks and pins at the
 * side, and the running screen in its place when it is live. */
export function Refine({ worker, run, item, screens, t, open, working, live, onLive, act, oneshotAdopt }: {
  worker: import('@/components/UiImprove').WorkerControl
  run: Run; item: Item; screens: Screen[]; t: (s: string) => string; open: boolean; working: boolean
  live: Live | null; onLive: (on: boolean) => void; act: (tail: string, body?: unknown) => Promise<boolean>
  oneshotAdopt?: () => Promise<boolean>
}) {
  const [width, setWidth] = useState(PC)
  const [backend, setBackend] = useState(false)
  const [side, setSide] = useState<Side>(item.mockups || Object.values(item.views ?? {}).some((v) => v.mockup) ? 'mockup' : 'after')
  const [variantElement, setVariantElement] = useState<VariantElement | null>(null)
  const [pins, setPins] = useState<Pin[]>([])
  const [targets, setTargets] = useState<Target[]>([])
  const [hold, toast] = useGrace()
  const image = useImage()
  const repo = useContext(PictureRoot)
  const rounds = item.rounds ?? []
  const [picked, setPicked] = useState<number | null>(null)   // a round's number; none is the latest
  const [at, setAt] = useState(0)   // which picked screen the pictures, pins and live frame are on
  const screen = screens[Math.min(at, screens.length - 1)]
  const done = item.state === 'done'
  const pinning = open && picked === null && done
  const { frame, menu, setMenu } = useFrameMenu(pinning, screen.name, width)
  const scope = `${item.id}-${picked}-${rounds.length}`
  const [draftScope, setDraftScope] = useState(scope)
  const [tabScope, setTabScope] = useState(at)
  if (draftScope !== scope) {
    setDraftScope(scope); setTabScope(at); setPins([]); setTargets([]); setMenu(null); setVariantElement(null); setBackend(false)
  } else if (tabScope !== at) {
    setTabScope(at); setMenu(null); setVariantElement(null)
  }
  const many = screens.length > 1
  const countFor = (name: string) => pins.filter((p) => p.screen === name).length + targets.filter((x) => x.screen === name).length
  const screenPins = pins.filter((p) => p.screen === screen.name).length
  const touchedNames = screens.map((s) => s.name).filter((name) => countFor(name) > 0)
  const summary = pins.length > 0 || targets.length > 0
    ? `수정 대상: ${[
        ...(many && touchedNames.length ? [touchedNames.map(t).join(', ')] : []),
        ...(pins.length ? [`핀 ${pins.length}`] : []),
        ...(targets.length ? [`요소 ${targets.length}`] : []),
      ].join(' · ')}`
    : undefined
  const jumpScreen = (name: string) => {
    const idx = screens.findIndex((s) => s.name === name)
    if (idx >= 0) setAt(idx)
  }
  const round = picked === null ? null : rounds[picked]
  const shown = round ?? item
  const view = viewOf(shown, screen.name, screens[0].name)
  const hasMockup = Boolean(view?.mockup || shown.mockups?.[screen.name])
  const [fw, fh] = frameSize(width, screen.size)
  const variantBusy = !!item.variants || item.state === 'variants'
  const current = round ?? rounds[rounds.length - 1]
  const draftCheck = current?.n === 0 && item.studio?.impeccable_status
  const next = rounds.length
  const hasBefore = !run.oneshot || Boolean(screen.shots && Object.keys(screen.shots).length)
  const before = hasBefore ? screen.shots[String(width)] : undefined
  const after = view?.shots?.[String(width)]
  const [share] = useChanged(hasBefore ? [[image(before), image(after)]] : [])
  const r = reach(run, screens, (name) => viewOf(shown, name, screens[0].name)?.fates)
  const fates = view?.fates
  const widths = broken(view?.findings)
  const shared = screens.filter((s) => !s.size && (!s.surface || s.surface === 'app') &&
    (shown.consistency?.shell_screens?.includes(s.name) ?? true))
  const since = item.since ?? 0   // rounds before it stand on an older base and are kept to read only
  const others = (run.candidates?.items ?? []).filter((i) => i.state === 'done' && i.id !== item.id)
  const label = (x: { n: number; request: { back?: number } | null }) => x.n === 0 ? '만듦'
    : x.request?.back !== undefined ? `←${x.request.back}` : x.n === since ? '옮김' : '수정'
  // A right-click on the after picture asks the server what was under it (`ui_refine.element`); a place with no
  // recorded element, or a shot from before the boxes, offers only the pin.
  const menuOn = (pin: Pin, place: { x: number; y: number }) => {
    const query = new URLSearchParams({ path: pin.side === 'after' ? after ?? '' : '', x: String(pin.x), y: String(pin.y) })
    setMenu({ at: place, pin })
    void api.get(`/api/ui/runs/${run.id}/element?${query}`, repo ?? undefined)
      .then((res) => res.ok ? res.json() as Promise<Found> : null).catch(() => null)
      .then((found) => setMenu((m) => m?.pin === pin ? { ...m, found } : m))
  }
  const target = (found: Found, whole: boolean) => setTargets((xs) => [...xs, targetOf(found, whole, screen.name)])
  // The live app opens the tab's screen: the same server, its path.
  const here = live?.url ? { ...live, url: new URL(screen.path, live.url).href } : live
  const framed = !!here && here.state !== 'refused' && here.state !== 'failed'
  const group: Shot[] = [
    ...(hasBefore ? [{ title: `전 · ${t(screen.name)}`, shots: screen.shots }] : []),
    { title: `후 · ${current ? `${current.n}회차` : ''} · ${t(screen.name)}`, shots: view?.shots ?? {} }]
  const afterIndex = hasBefore ? 1 : 0
  const big = side === 'overlay' && hasBefore
    ? <div className="relative">{repo && before && <img src={image(before)} alt={`${screen.name} 전`} className="block w-full rounded-md" />}
      {repo && after && <img src={image(after)} alt="" className="absolute inset-0 w-full rounded-md opacity-50" />}</div>
    : side === 'mockup' && hasMockup ? <Frame key={`${item.id}-${screen.name}-${current?.n}`} frame={frame} width={fw} height={fh} sandbox="allow-scripts"
      url={`/api/ui/runs/${run.id}/candidates/${item.id}/mockup?${new URLSearchParams({ ...(repo ? { repo } : {}), screen: screen.name,
        ...(round ? { round: String(round.n) } : {}), ...(!round && item.variants?.shown ? { variant: String(item.variants.shown) } : {}),
        ...(pinning ? { pick: '1' } : {}) })}`} />
    : pinning ? <PinBoard src={side === 'before' && hasBefore ? before : after} alt={`${t(screen.name)} ${side === 'before' && hasBefore ? '전' : '후'} · ${width}px`}
      side={side === 'before' && hasBefore ? 'before' : 'after'} width={width} screen={screen.name} pins={pins} onPin={(p) => setPins([...pins, p])}
      onMenu={side !== 'before' || !hasBefore ? menuOn : undefined} />
    : <ShotButton group={group} index={side === 'before' && hasBefore ? 0 : afterIndex} width={width} size={screen.size} />
  return <>
    {item.composition && <div className="text-sm font-medium">조합 · {letter(item.composition.system)} 기준
      {Object.entries(item.composition.screens).map(([name, id]) => {
        const phone = item.composition?.phones?.[name]
        return <span key={name}> · {t(name)}({phone ? `PC ${letter(id)} · 휴대폰 ${letter(phone)}` : letter(id)})</span>
      })}</div>}
    {!!shown.consistency?.issues.length && <section role="alert" className="space-y-2 rounded-lg border border-wait/50 bg-wait/10 p-3">
      <strong>화면 일관성 · {(round ?? item).consistency?.repaired ? '자동 교정 1회 후 남은 차이' : '화면별 차이'}</strong>
      <ul>{(round ?? item).consistency?.issues.map((x, i) => <li key={i} className="break-words">
        {x.severity === 'critical' ? '치명적' : '경고'} · {t(x.screen)} · {x.width}px · {x.kind} · {x.detail}</li>)}</ul>
      {many && (!shared.length || shared.some((s) => s.name === screen.name)) && open && !round && !item.variants &&
        <Btn disabled={working} onClick={() => act('sync-system', { anchor_screen: screen.name })}>
        {t(screen.name)} 기준으로 글꼴·스타일·공통 조작부 맞추기</Btn>}
    </section>}
    <div className="flex flex-wrap items-center gap-2">
      {!screen.size && <RatioSeg width={width} setWidth={setWidth} />}
      {many && <Seg label="고른 화면" value={at} onChange={setAt} options={screens.map((s, i) => {
        const n = countFor(s.name)
        return [i, n > 0 ? `${t(s.name)} (${n})` : t(s.name)]
      })} />}
      <span className="grow" />
      {rounds.length > 0 && <div role="tablist" aria-label="회차" className="flex flex-wrap items-center gap-1">
        {rounds.map((x, n) => <span key={x.n} className="flex items-center gap-1">{n > 0 && <span className="text-faint">→</span>}
          <button type="button" role="tab" aria-selected={x === current}
            onClick={() => setPicked(x.n === rounds.length - 1 ? null : x.n)}
            className={cn('rounded-md border px-2 py-1 text-[12px]', x === current ? 'border-primary bg-primary/10 font-medium' : 'border-border hover:bg-secondary')}>
            {x.n} {label(x)}</button></span>)}
        {!done && <><span className="text-faint">→</span>
          <span className="rounded-md border border-dashed border-primary/60 px-2 py-1 text-[12px] text-muted-foreground">{next} 만드는 중</span></>}
      </div>}
      {open && done && round && round.n >= since && <Btn tone="ghost" disabled={working}
        onClick={() => { act('restore', { round: round.n }); setPicked(null) }}>{round.n}회차로 되돌리기</Btn>}
    </div>
    {!hasMockup && framed && here ? <LiveView key={screen.name} live={here} width={width} size={screen.size} before={<ShotButton group={group} index={0} width={width} size={screen.size} />}
      variants={item.variants} making={item.state === 'variants'} working={working} t={t} next={next}
      act={(tail, body) => act(tail, tail === 'variants' ? { ...(body as object), screen: screen.name } : body)}
      onRequest={pinning ? (found) => target(found, !!found.run) : undefined} />
    : <div className="grid items-start gap-4 @4xl:grid-cols-[minmax(0,1fr)_340px]">
      <div className="min-w-0 space-y-3">
        {here && <LiveView live={here} width={width} before={null} working={working} t={t} next={next} making={false} act={act} />}
        <div className="flex flex-wrap items-center gap-2">
          <Seg label="전후" value={hasBefore || (side !== 'before' && side !== 'overlay') ? side : 'after'} onChange={setSide}
            options={[...(hasMockup ? [['mockup' as const, `실시간 목업${current ? ` (${current.n}회차)` : ''}`] as [Side, string]] : []),
              ['after', hasMockup ? `${hasBefore ? '후 ' : ''}그림 (핀${screenPins > 0 ? ` ${screenPins}` : ''})` : `후${current ? ` (${current.n}회차)` : ''}${screenPins > 0 ? ` (핀 ${screenPins})` : ''}`],
              ...(hasBefore ? [['before', '전'] as [Side, string], ['overlay', '겹쳐 보기'] as [Side, string]] : [])]} />
          <span className="grow" />
          {pinning && side !== 'overlay' && <span className="text-faint">{side === 'mockup'
            ? `${screenPins > 0 ? `핀 ${screenPins}개 · ` : ''}클릭·호버: 목업 조작 · 우클릭: 요소 수정·변형·핀`
            : `${side === 'after' ? '우클릭: 대상 지정 · ' : ''}클릭: 핀 찍기`}</span>}
        </div>
        <div className={cn(width !== PC && 'mx-auto max-w-[375px]')}>{big}</div>
        <div className={cn('grid gap-4', hasBefore && '@2xl:grid-cols-[160px_minmax(0,1fr)]')}>
          {hasBefore && (side !== 'before' ? <div><div className="mb-1 text-muted-foreground">전</div>
            <ShotButton group={group} index={0} width={width} size={screen.size} /></div> : <div />)}
          <div className="min-w-0 space-y-2">
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5">
              {hasBefore && <><dt className="text-muted-foreground">바뀐 정도</dt><dd title={diffTitle(share)}><b>{measured(share)}</b> · 전 대비</dd></>}
              <dt className="text-muted-foreground">뺀 것 / 접은 것</dt><dd>뺌 {fates?.dropped.length ?? '—'} · 접음 {fates?.folded.length ?? '—'}
                {r.all > 0 && <span className={r.reached === r.all ? '' : ' text-destructive'}> · 할 수 있는 일 {r.reached}/{r.all} 닿음</span>}</dd>
              {widths.length > 0 && <><dt className="text-muted-foreground">폭 검사</dt>
                <dd className="text-destructive">✗ {widths.map((w) => `${w}px`).join(' · ')}</dd></>}
              <dt className="text-muted-foreground">{current ? `${current.n}회차` : '이번 회차'}</dt>
              <dd><Said line={t((round ? round.label : item.label) || item.aim || '')} more={[shown.summary ? t(shown.summary) : '']} /></dd>
            </dl>
            <CraftNotes findings={view?.findings} />
            <details className={cn(card, 'py-2')}>
              <summary className="cursor-pointer text-muted-foreground">검사 발견 · 바뀐 파일 · 커밋</summary>
              {draftCheck && <p className="mt-2">Impeccable 초안 검사 · {{
                done: '완료', unavailable: '로컬 검사기가 없어 건너뜀', failed: '실패', timeout: '시간 초과',
              }[draftCheck]}</p>}
              {shown.request && <p className="mt-2">요청 — {asked(shown.request, t, many)}</p>}
              {!!shown.structural?.length && <p className="mt-2 text-wait">구조 변경 — {shown.structural.join(', ')}</p>}
              {!!item.reverted?.length && <p className="mt-1 text-faint">되돌린 테스트 파일 — {item.reverted.join(', ')}</p>}
              {!!shown.files?.length && <p className="mt-1 font-mono text-[11.5px] text-faint">{shown.files.join(' · ')}</p>}
              {shown.commit && <p className="mt-1 font-mono text-[11.5px] text-faint">{item.branch} · {shown.commit.slice(0, 10)}</p>}
            </details>
          </div>
        </div>
      </div>
      <aside className={cn(card, 'min-w-0 space-y-4')}>
        {hasMockup && !round && (variantElement || variantBusy) && <VariantPanel key={`${item.id}-${at}-${picked}`}
          element={variantElement} setElement={setVariantElement} variants={item.variants} making={item.state === 'variants'}
          working={working || !done} t={t} next={next}
          act={(tail, body) => act(tail, tail === 'variants' ? { ...(body as object), screen: screen.name } : body)} />}
        {done && !!shown.problems?.length && <ProblemNote problems={shown.problems} className="text-destructive" />}
        {hasMockup && item.state === 'variants' ? null : !done ? <>
          <div className="font-heading text-[13.5px] font-semibold">{next}회차 만드는 중</div>
          {item.request && <div className="rounded-md bg-secondary p-2.5">{asked(item.request, t, many)}
            {(item.request.pins.length > 0 || !!item.request.targets?.length) && <div className="mt-1 text-muted-foreground">
              핀 {item.request.pins.length} · 대상 {item.request.targets?.length ?? 0}</div>}</div>}
          <Making item={item} since={run.live?.since} />
          {item.state === 'repair' && !!item.problems?.length && <ProblemNote problems={item.problems} className="text-wait" />}
        </> : pinning && !variantBusy ? <RevisionForm key={scope} pins={pins} setPins={setPins} working={working} next={next} many={many}
          extra={targets.length > 0} targetCount={targets.length} touchedScreens={touchedNames.length} summary={summary}
          onClear={() => { setPins([]); setTargets([]) }} onScreen={jumpScreen} t={t}
          rows={<TargetRows targets={targets} setTargets={setTargets} working={working} many={many} t={t} onScreen={jumpScreen} />}
          onSend={async (text, scope, deep) => {
            const ok = await act('revise', { text, pins, targets, screen: screen.name, scope, deep })
            if (ok) { setPins([]); setTargets([]) }
            return ok
          }} />
          : <p className="text-muted-foreground">{round ? `${round.n}회차를 보는 중` : `후보 ${letter(item.id)} · ${t(named(item))}`}</p>}
        {open && done && <div className="space-y-2 border-t border-border pt-4">
          {!hasMockup && !live && <Btn className="w-full justify-center" disabled={working} onClick={() => onLive(true)}>실시간 화면에서 고치기</Btn>}
          {round === null && !variantBusy && <TakePart others={others} next={next} working={working} t={t}
            many={many} screenName={t(screen.name)}
            take={async (source, part, takeScope) => {
              const ok = await act('revise', many && takeScope === 'all'
                ? { take: { source, part }, scope: 'all' }
                : many
                  ? { take: { source, part, screen: screen.name }, screen: screen.name, scope: 'current' }
                  : { take: { source, part }, screen: screen.name, scope: 'current' })
              if (ok) { setPins([]); setTargets([]) }
              return ok
            }} />}
          {item.visual_review && !!item.problems?.length ? (
            <p className="text-sm text-wait">위 문제를 수정한 뒤 다시 검증한 시안을 적용할 수 있습니다.</p>
          ) : oneshotAdopt ? (
            <Btn tone="primary" className="w-full justify-center" disabled={working || variantBusy}
              onClick={() => void oneshotAdopt()}>이 디자인으로 프런트엔드 만들기 →</Btn>
          ) : <>
            {worker.picker}
            {hasMockup && <label className="flex items-start gap-2">
              <input type="checkbox" className="mt-0.5" checked={backend} disabled={working}
                onChange={(e) => setBackend(e.target.checked)} />
              이 시안에 필요한 백엔드·API 변경 허용
            </label>}
            <Btn className="w-full justify-center" disabled={working || variantBusy || !worker.value.model}
              onClick={() => act('adopt', hasMockup && backend ? { ...worker.value, backend } : worker.value)}>이대로 적용 →</Btn>
          </>}
          <Btn tone="danger" className="w-full justify-center" disabled={working}
            onClick={() => hold(`후보 ${letter(item.id)} 버림`, () => act('drop'))}>이 후보 버리기</Btn>
        </div>}
      </aside>
    </div>}
    {menu && <Menu at={menu.at} found={menu.found} close={() => setMenu(null)} items={[
      ...(hasMockup && !variantBusy && menu.found?.run ? [entry('이 목록 전체를 세 가지로', `${menu.found.run.count}행`,
        () => setVariantElement({ ...menu.found!, whole: true }))] : []),
      ...(hasMockup && !variantBusy && menu.found ? [entry(menu.found.run ? '이 행만 세 가지로' : '이 요소를 세 가지로', '',
        () => setVariantElement({ ...menu.found!, whole: false }))] : []),
      ...(menu.found?.run ? [entry('이 목록 전체 고치기', `${menu.found.run.count}개 함께`, () => target(menu.found!, true))] : []),
      ...(menu.found ? [entry(menu.found.run ? '이 요소만 고치기' : '이 요소 고치기', '', () => target(menu.found!, false))] : []),
      entry('여기에 핀 찍기', '', () => setPins([...pins, menu.pin]))]} />}
    {toast}
  </>
}

/** One part of another built candidate, named in the person's words, brought into this one as its next round. */
function TakePart({ others, next, working, t, many, screenName, take }: {
  others: Item[]; next: number; working: boolean; t: (s: string) => string; many: boolean; screenName: string
  take: (source: number, part: string, scope: 'current' | 'all') => Promise<boolean>
}) {
  const [from, setFrom] = useState<number | null>(null)
  const [part, setPart] = useState('')
  const [scope, setScope] = useState<'current' | 'all'>('current')
  const [sending, setSending] = useState(false)
  const sendingRef = useRef(false)
  if (!others.length) return null
  const busy = working || sending
  const source = others.find((i) => i.id === from) ?? others[0]
  if (from === null) return <Btn className="w-full justify-center" disabled={busy} onClick={() => setFrom(others[0].id)}>
    {others.length === 1 ? `후보 ${letter(others[0].id)}에서 가져오기` : '다른 후보에서 가져오기'}</Btn>
  return <form className="space-y-2 rounded-md border border-border p-2.5" onSubmit={async (e) => {
    e.preventDefault()
    if (sendingRef.current || working || !part.trim()) return
    sendingRef.current = true
    setSending(true)
    try {
      const ok = await take(source.id, part.trim(), scope)
      if (ok) { setFrom(null); setPart(''); setScope('current') }   // a refusal keeps the words
    } finally {
      sendingRef.current = false
      setSending(false)
    }
  }}>
    {others.length > 1 && <Seg label="가져올 후보" value={source.id} onChange={(v) => { if (!busy) setFrom(v) }}
      options={others.map((i) => [i.id, `후보 ${letter(i.id)}`])} />}
    {many && <label className="block">대상 화면 <select value={scope} disabled={busy} onChange={(e) => setScope(e.target.value as 'current' | 'all')}>
      <option value="current">이 화면만 ({screenName})</option>
      <option value="all">모든 화면 함께</option>
    </select></label>}
    <input aria-label={`후보 ${letter(source.id)}에서 가져올 부분`} autoFocus maxLength={300} value={part} disabled={busy}
      placeholder={`후보 ${letter(source.id)} · ${t(named(source))}의 어느 부분`} onChange={(e) => setPart(e.target.value)}
      className="w-full rounded-md border border-input bg-background px-2 py-1" />
    <div className="flex justify-end gap-2">
      <Btn tone="ghost" disabled={busy} onClick={() => { setFrom(null); setPart(''); setScope('current') }}>취소</Btn>
      <Btn type="submit" tone="primary" disabled={busy || !part.trim()}>{next}회차로 가져오기</Btn></div>
  </form>
}
