import { useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { Popover } from '@base-ui/react/popover'
import { ArrowRight, ListPlus, Maximize2, Minimize2, MousePointer2, X } from 'lucide-react'
import { Btn, Modal } from '@/components/Modal'
import { asked, letter, named, viewOf, type Act, type Item, type OneshotUiBridge, type Round } from '@/components/UiCandidates'
import { Making } from '@/components/UiCompare'
import { EditQueue } from '@/components/UiEditQueue'
import type { Run, Screen, WorkerControl } from '@/components/UiImprove'
import { ProblemNote, Seg } from '@/components/UiKit'
import { Frame, VariantPanel, type VariantElement } from '@/components/UiLive'
import { Annotations, type Pin } from '@/components/UiRevise'
import { frameSize, PC } from '@/components/UiRatio'
import { ScreenLayers, ScreenProblems, type ScreenPosition } from '@/components/UiScreens'
import { Textarea } from '@/components/ui/textarea'
import { Layer } from '@/lib/layer'
import { PictureRoot } from '@/lib/picture'
import { targetOf, useImage, type Found } from '@/lib/uiDiff'
import { complete, hasHtml, MOCKUP_SANDBOX, partLabel, previewFile, rootOf, useEditQueue, useFrameMenu, type Edit as QueuedEdit, type Live } from '@/lib/uiLive'
import { cn } from '@/lib/utils'

const round = (i: Item) => i.rounds?.at(-1)?.n
const issueCount = (i: Item) => i.problems?.length ?? 0
const revision = (i: Item) => `${i.id}-${round(i)}`
type Selection = { part: Found; from: string; text: string; key: string }

export function Studio({ run, screens, working, act, t, children, worker, oneshot, live, onLive, selected, setSelected, width, setWidth }: ScreenPosition & {
  worker: WorkerControl; oneshot?: OneshotUiBridge; live: Live; onLive: (path: string) => void
  run: Run; screens: Screen[]; working: boolean; act: Act; t: (s: string) => string
  children: (choose: (id: number) => void, queued: (i: Item) => boolean) => ReactNode
}) {
  const c = run.candidates!
  const items = c.items.filter(i => i.state !== 'dropped')
  const [id, setId] = useState(c.focus)
  const [large, setLarge] = useState(false)
  const [compare, setCompare] = useState(false)
  const [before, setBefore] = useState(false)
  const [selection, setSelection] = useState<Selection>()
  const [reveal, setReveal] = useState<QueuedEdit>()
  const [picked, setPicked] = useState<number>()
  const [edit, setEdit] = useState<{ key: string; pin?: Pin }>()
  const item = items.find(i => i.id === id) ?? items.find(i => screens.some(s => previewFile(i, s.name))) ?? items[0]
  const queue = useEditQueue(run.id, items, item)
  const rounds = item.rounds ?? []
  const history = rounds.find(r => r.n === picked && r.n !== round(item))
  const shown = history ?? item
  const pending = screens.filter(s => !previewFile(item, s.name))
  const screen = screens.find(s => s.name === (item.variants?.screen ?? selected))
    ?? screens.find(s => c.progressive && s.name === item.studio?.keystone && previewFile(item, s.name))
    ?? screens.find(s => previewFile(item, s.name)) ?? screens[0]
  const image = useImage()
  const original = image(screen.shots?.[String(width || PC)])
  const now = before && original
  const ready = history ? history.mockups?.[screen.name] || history.views?.[screen.name]?.mockup : previewFile(item, screen.name)
  const key = JSON.stringify([revision(item), history?.n, screen.name, width, ready])
  const target = selection?.key === key ? selection : undefined
  const done = run.state === 'done' && item.state === 'done'
  const editable = done && !history && !run.stale && !item.variants && round(item) !== undefined
  const annotate = edit?.key === revision(item) ? edit : undefined
  const select = (name: string) => { setSelected(name); setBefore(false); setReveal(undefined) }
  const choose = (value: number) => {
    setBefore(value === 0); setReveal(undefined); setSelection(undefined); setCompare(false)
    if (value) { setId(value); setPicked(undefined) }
  }
  const locate = (edit: QueuedEdit) => {
    select(edit.screen); setWidth(edit.width); setReveal({ ...edit }); setPicked(undefined)
  }
  const expand = (only?: string) => act(`${item.id}/expand`, { screen: only, round: round(item) })
  useEffect(() => {
    if (!large) return
    const close = (e: KeyboardEvent) => { if (e.key === 'Escape' && !e.defaultPrevented && !document.querySelector('dialog[open],[data-ui-edit]')) setLarge(false) }
    window.addEventListener('keydown', close)
    return () => window.removeEventListener('keydown', close)
  }, [large])
  if (compare) return <>
    <Btn onClick={() => setCompare(false)}>← 눌러보며 비교</Btn>
    {children(choose, i => !!queue.current(i))}
  </>
  const issues = shown.problems?.length ?? 0
  const lastBatch = item.rounds?.at(-1)?.request?.batch_id
  const partial = c.progressive && pending.length > 0
  const repair = editable && c.progressive && item.studio && !queue.draft
    ? () => void act(`${item.id}/revise`, { scope: 'problems', round: round(item) }) : undefined
  const html = c.progressive || hasHtml(item)
  const controls = !target && !now && !annotate
  const showNext = controls && done && !item.variants && !history && !partial
  return <section aria-label="인터랙티브 시안" data-ui-studio="" className={cn('space-y-2 [--preview-height:max(420px,calc(100dvh-340px))]',
    large && 'fixed inset-0 z-40 overflow-auto bg-background p-3 [--preview-height:max(360px,calc(100dvh-190px))]')}>
    <div className={cn('flex flex-wrap items-center gap-2', large && 'sticky -top-3 z-10 bg-background py-1')}>
      {target ? <strong className="py-1 text-sm">원본 선택 · {t(screen.name)} → 후보 {letter(item.id)}</strong>
        : annotate ? <Btn onClick={() => setEdit(undefined)}>← 시안으로</Btn>
        : <Seg label="후보" value={now ? 0 : item.id} onChange={choose}
        options={[...items.map((i): [number, ReactNode] => [i.id, <span key={i.id} className="flex items-center gap-2">
          <b className="text-sm">{letter(i.id)}</b><span className="hidden max-w-44 truncate @3xl:inline">{t(named(i))}</span>
          {i !== item && queue.current(i) && <span>예약 {queue.current(i)!.targets.length}건</span>}
          {i.state !== 'done' && <span>제작 중</span>}</span>]), ...(original ? [[0, '원본 캡처'] as [number, string]] : [])]} />}
      {controls && rounds.length > 1 && !item.variants &&
        <select aria-label="회차" value={history?.n ?? round(item)} className="h-8 max-w-32 rounded-md border border-input bg-background px-2 text-[13px]"
          onChange={e => { setPicked(+e.target.value === round(item) ? undefined : +e.target.value); setReveal(undefined) }}>
          {rounds.slice().reverse().map(r => <option key={r.n} value={r.n}>
            {r.n}회차{r.n === round(item) ? ' · 최신' : r.n === 0 ? ' · 최초' : ''}</option>)}
        </select>}
      {controls && !history && (queue.draft || lastBatch) && <EditQueue key={queue.draft?.batch_id ?? `done-${lastBatch}`}
        draft={queue.draft} stale={queue.stale} screens={screens} update={queue.update}
        item={item} items={items} working={working} editable={editable} stopped={run.state === 'stopped'} act={act} locate={locate} t={t} />}
      <div className="ml-auto flex max-w-full flex-wrap items-center gap-1.5 w-full @lg:w-auto">
        {!target && !screen.size && <Seg label="화면비" value={width} onChange={setWidth}
          options={[[0, '창 맞춤'], [PC, <>PC<span className="sr-only @lg:not-sr-only"> · {PC}</span></>],
            [375, <>휴대폰<span className="sr-only @lg:not-sr-only"> · 375</span></>]]} />}
        <Btn tone="ghost" aria-label={large ? '확대 닫기' : '넓게 보기'} onClick={() => setLarge(!large)}>
          {large ? <Minimize2 size={16} /> : <Maximize2 size={16} />}</Btn>
        {showNext && (queue.draft ? <span className="text-[13px] text-wait">수정 예약을 먼저 처리하세요</span>
          : <ApplyDesign key={revision(item)} item={item} run={run} worker={worker} screens={screens} working={working}
              act={act} select={select} t={t} oneshot={oneshot} repair={repair}
              otherDrafts={items.reduce((n, i) => n + (queue.current(i)?.targets.length ?? 0), 0)} />)}
        {controls && partial && editable && !queue.draft && <Btn tone="primary" disabled={working}
          onClick={() => void expand()}>후보 {letter(item.id)} 나머지 {pending.length}개 만들기</Btn>}
      </div>
    </div>
    {screens.length > 1 && <ScreenLayers screens={screens} screen={screen} t={t} select={s => select(s.name)} disabled={!!target || !!item.variants}
      label={name => c.progressive && item.state === 'done' && !previewFile(item, name) ? `${t(name)} · 미생성` : t(name)} />}
    {controls && history && <div className="flex flex-wrap items-center gap-2 rounded-md bg-secondary px-3 py-2 text-[13px]">
      <span className="min-w-0 flex-1 truncate">{history.n}회차 미리보기 · {history.request ? asked(history.request, t) : history.summary}</span>
      <Btn tone="ghost" onClick={() => setPicked(undefined)}>최신 회차로</Btn>
      {done && history.n >= (item.since ?? 0) && !queue.draft && !run.stale && <Btn disabled={working}
        onClick={async () => { if (await act(`${item.id}/restore`, { round: history.n })) setPicked(undefined) }}>{history.n}회차로 되돌리기</Btn>}
    </div>}
    {now ? <img src={now} alt={`${t(screen.name)} 원본 캡처`} className="mx-auto block max-w-full rounded-md border" />
      : annotate || !html ? <Annotations key={revision(item)} run={run} item={item} screen={screen} screens={screens} t={t}
        view={viewOf(shown, screen.name, screens[0].name)} width={width || PC} working={working} pin={annotate?.pin}
        editable={editable} live={live.rid === run.id && live.cid === item.id && live.state !== 'off' ? live : undefined}
        onLive={() => onLive(`/api/ui/runs/${run.id}/candidates/${item.id}/live`)} select={select}
        act={(tail, body) => act(`${item.id}/${tail}`, body)} />
      : ready ? <Play key={key} run={run} t={t} screen={screen} target={target} history={history}
        setTarget={value => setSelection(value && { key, ...value })}
        screens={screens} select={s => select(s.name)} item={item} width={width} editable={editable} working={working} act={act}
        shrink={() => setLarge(false)} queue={queue} reveal={reveal} annotate={pin => setEdit({ key: revision(item), pin })}
        sources={items.filter(i => item.mockups && i.id !== item.id && i.state === 'done' && !i.variants &&
          round(i) !== undefined && i.mockups?.[screen.name])} />
      : <div className="flex min-h-72 flex-col items-center justify-center gap-3 rounded-lg border border-dashed border-border p-6">
        {item.state === 'done' ? <>
          <strong>{t(screen.name)}</strong>
          <p className="text-muted-foreground">{history ? '이 회차에는 이 화면이 없습니다.' : '아직 만들지 않은 화면입니다.'}</p>
          {c.progressive && !history && <Btn disabled={working || !editable || !!queue.draft} onClick={() => void expand(screen.name)}>
            후보 {letter(item.id)}에서 이 화면 만들기</Btn>}
        </> : <Making item={item} since={run.live?.since} />}</div>}
    {controls && item.state === 'done' && <div className="flex flex-wrap items-center gap-2 text-[13px]">
      {partial && !history && <span className="text-muted-foreground">화면과 상태 {screens.length - pending.length}/{screens.length}</span>}
      {issues > 0 && (html && c.progressive ? <ScreenProblems key={history?.n ?? round(item)} problems={shown.problems!} screens={screens}
        select={select} t={t} working={working} repair={partial ? repair : undefined} />
        : <ProblemNote problems={shown.problems!} className="text-destructive" />)}
      <span className="grow" />
      {ready && editable && !queue.draft && <Btn tone="ghost" onClick={() => setEdit({ key: revision(item) })}>핀·전체 수정</Btn>}
      {!large && <Btn tone="ghost" onClick={() => setCompare(true)}>{c.progressive &&
        items.filter(i => complete(i, screens)).length < 2 ? '비교 통계·후보 관리' : '통계·화면별 조합'}</Btn>}
    </div>}
  </section>
}

function ApplyDesign({ item, run, screens, worker, working, act, t, select, oneshot, repair, otherDrafts }: {
  item: Item; run: Run; screens: Screen[]; worker: WorkerControl; working: boolean; act: Act
  t: (s: string) => string; select: (name: string) => void; oneshot?: OneshotUiBridge
  repair?: () => void; otherDrafts: number
}) {
  const [open, setOpen] = useState(false)
  const [backend, setBackend] = useState(false)
  const [approved, setApproved] = useState(false)
  const sending = useRef(false)
  const issues = item.visual_review && !!item.problems?.length
  const blocked = working || !!run.stale || (issues && (!approved || !!oneshot || round(item) === undefined))
    || (!oneshot && !worker.value.model)
  const close = () => { setOpen(false); setApproved(false); setBackend(false) }
  const submit = async () => {
    if (blocked || sending.current) return
    sending.current = true
    try {
      if (oneshot) await oneshot.adopt(item.id)
      else await act(`${item.id}/adopt`, { ...worker.value, ...(backend && { backend }),
        ...(issues && { approve_issues_at: round(item) }) })
      close()
    } finally { sending.current = false }
  }
  return <>
    <Btn tone="primary" className="ml-auto h-9 px-3 text-sm font-semibold" aria-haspopup="dialog" disabled={working || !!run.stale} onClick={() => setOpen(true)}>
      다음 · {oneshot ? '제작' : '적용'} <ArrowRight size={15} /></Btn>
    {open && <Modal wide locked={working} title={`후보 ${letter(item.id)} ${oneshot ? '제작' : '적용'}`} onClose={close} foot={<>
      <Btn disabled={working} onClick={close}>취소</Btn>
      <Btn tone="primary" className="h-9 px-3 text-sm" disabled={blocked} onClick={() => void submit()}>
        {oneshot ? '이 디자인으로 프런트엔드 만들기 →' : '승인하고 구현 시작'}</Btn>
    </>}>
      <div className="space-y-4 text-sm break-keep [overflow-wrap:anywhere]">
        <div className="space-y-1">
          <p className="font-semibold">{t(named(item))} · {round(item) ?? 0}회차 · 화면과 상태 {screens.length}개</p>
          <p className="text-muted-foreground">{oneshot ? '선택한 시안으로 프런트엔드를 만듭니다.'
            : '이 시안으로 구현 작업을 시작합니다. 작업이 끝나면 PR에서 변경 사항을 검토합니다.'}</p>
          {otherDrafts > 0 && <p className="text-wait">다른 후보에 예약한 수정 {otherDrafts}건은 포함되지 않습니다.</p>}
        </div>
        {issues && <div className="space-y-2 border-y border-border py-3">
          <ScreenProblems problems={item.problems!} screens={screens} t={t} select={name => { close(); select(name) }} working={working} />
          {oneshot ? <p>시안의 지적을 먼저 수정하세요.</p> :
            <label className="flex cursor-pointer items-start gap-2">
              <input className="mt-0.5 size-4 shrink-0" type="checkbox" checked={approved} disabled={working} onChange={e => setApproved(e.target.checked)} />
              <span className="font-medium">지적 {issueCount(item)}건을 구현 작업에 넘기고 승인합니다.
                <span className="mt-1 block text-[13px] font-normal text-muted-foreground">실제 화면에서 각 지적을 확인하고 남은 문제를 수정합니다.</span>
              </span>
            </label>}
          {repair && <Btn disabled={working} onClick={() => { close(); repair() }}>문제 있는 화면만 보정</Btn>}
        </div>}
        {!oneshot && <>
          {worker.picker}
          {hasHtml(item) && <label className="flex items-center gap-2">
            <input className="size-4 shrink-0" type="checkbox" checked={backend} disabled={working} onChange={e => setBackend(e.target.checked)} />
            이 시안에 필요한 백엔드·API 변경 허용
          </label>}
        </>}
      </div>
    </Modal>}
  </>
}

function Play({ run, item, screen, screens, sources, select, width, t, editable, working, act, target, setTarget, shrink, queue, reveal, history, annotate }: {
  history?: Round; annotate: (pin: Pin) => void
  queue: ReturnType<typeof useEditQueue>; reveal?: QueuedEdit
  target?: Selection; setTarget: (value?: Omit<Selection, 'key'>) => void
  shrink: () => void
  run: Run; item: Item; screen: Screen; screens: Screen[]; sources: Item[]; select: (s: Screen) => void
  width: number; t: (s: string) => string; editable: boolean; working: boolean; act: Act
}) {
  const repo = useContext(PictureRoot)
  const [variant, setVariant] = useState<VariantElement | null>(null)
  const [picking, setPicking] = useState(false)
  const [notice, setNotice] = useState('')
  const source = sources.find(i => revision(i) === target?.from)
  const last = item.rounds?.at(-1)?.request
  const changed = !last?.batch_id && last?.targets?.find(p => p.screen === screen.name)
  const navigate = (name: string, href: string) => {
    if (target) return
    let next = screens.find(s => s.name === name)
    if (!name && href) {
      try {
        const url = new URL(href, new URL(screen.path, 'https://preview.invalid/'))
        const matches = screens.filter(s => s.path === url.pathname + url.search + url.hash && url.origin === 'https://preview.invalid')
        next = matches.find(s => rootOf(s, screens) === s) ?? matches[0]
      } catch { /* A malformed link stays inside the preview. */ }
    }
    if (next) select(next)
    else setNotice('이 링크는 선택한 화면에 포함되지 않습니다.')
  }
  const escape = () => {
    if (!picking && !target) shrink()
    else { setPicking(false); setTarget(undefined) }
  }
  const a = useFrameMenu(editable && !target, screen.name, width || PC, undefined, navigate, escape)
  const b = useFrameMenu(editable && !!source, screen.name, width, undefined, undefined, escape)
  const recipient = a.frame
  useEffect(() => {
    const node = recipient.current
    if (!node || !reveal || reveal.screen !== screen.name || reveal.width !== width) return
    const locate = () => node.contentWindow?.postMessage({ type: 'ui-locate', selector: reveal.selector, text: reveal.text }, '*')
    locate()
    node.addEventListener('load', locate, { once: true })
    return () => node.removeEventListener('load', locate)
  }, [recipient, reveal, screen.name, width])
  const { frame, menu, setMenu } = source ? b : a
  const post = (data: object) => frame.current?.contentWindow?.postMessage(data, '*')
  const highlight = (index: number) => post({ type: 'ui-highlight', index })
  const close = () => { setMenu(null); setPicking(false); highlight(-1) }
  const cancel = () => { close(); setTarget(undefined); post({ type: 'ui-pick', on: false }) }
  const [fw, fh] = frameSize(width || PC, screen.size)
  const fluid = !width && !screen.size
  const preview = (i: Item, ref: typeof frame) => <Frame width={fw} height={fh} fluid={fluid} frame={ref}
    sandbox={MOCKUP_SANDBOX} title={`후보 ${letter(i.id)} · ${t(screen.name)}`}
    url={`/api/ui/runs/${run.id}/candidates/${i.id}/mockup?${new URLSearchParams({
      ...(repo ? { repo } : {}), screen: screen.name, studio: '1', v: String(history?.n ?? round(i) ?? 0),
      ...(history && { round: String(history.n) }), ...(i.variants?.shown && { variant: String(i.variants.shown) }) })}`} />
  const existing = (part: Found) => queue.targets.find(e => e.screen === screen.name && e.width === width && e.selector === part.selector)
  const save = async (found: Found, text: string, reserve: boolean) => {
    const part = target?.part ?? found
    const take = source && { source: source.id, screen: screen.name, round: round(source)!,
      part: partLabel(found), element: targetOf(found, false, screen.name) }
    if ((target && !source) || queue.stale) return false
    if (reserve) {
      const old = existing(part)
      const edit = { ...targetOf(part, false, screen.name), screen: screen.name, width, note: text, take: take ?? old?.take }
      queue.update(old ? queue.targets.map(e => e === old ? edit : e) : [...queue.targets, edit])
      cancel()
      setNotice('')
      return true
    }
    if (queue.draft) return false
    const ok = await act(`${item.id}/revise`, { text, targets: [{ ...targetOf(part, false, screen.name), width }],
      screen: screen.name, scope: 'current', round: round(item), take })
    if (ok) cancel()
    return ok
  }
  return <>
    <div className="flex flex-wrap items-center gap-2 text-[12.5px] text-muted-foreground">
      <span role="status" className="min-w-0 flex-1">
        {target ? source ? <><b className="text-foreground">후보 {letter(source.id)}에서 가져올 부분을 우클릭하세요.</b> 교체 대상 · {partLabel(target.part)}</>
          : '원본 후보가 바뀌었습니다. 다시 선택하세요.'
          : !editable ? run.state === 'done' ? '읽기 전용 미리보기' : '미리보기 · 작업이 끝나면 수정할 수 있습니다.'
          : picking ? '바꿀 부분을 눌러 선택하세요.' : notice || (a.failed
            ? '기존 위치를 찾을 수 없습니다. 수정한 화면을 직접 확인하세요.'
            : queue.draft ? '다른 부분도 우클릭해 추가하세요. 예약 목록에서 한 번에 수정할 수 있습니다.'
            : '직접 눌러보세요. 바꿀 부분은 우클릭하세요.')}
      </span>
      {editable && changed && !target && !picking && !queue.draft && <Btn tone="ghost"
        onClick={() => post({ type: 'ui-locate', selector: changed.selector, text: changed.text })}>수정한 부분 보기</Btn>}
      {target && <Btn onClick={cancel}>교체 취소</Btn>}
      {editable && (!target || source) && <Btn tone={picking ? 'primary' : 'ghost'} aria-pressed={picking} disabled={working}
        onClick={() => { setNotice(''); setPicking(!picking); post({ type: 'ui-pick', on: !picking }) }}>
        <MousePointer2 size={14} />{picking ? '선택 취소' : '부분 선택'}</Btn>}
    </div>
    {(variant || item.variants || item.state === 'variants') && <section aria-label="변형 선택" className="space-y-2">
      <VariantPanel element={variant} setElement={setVariant} variants={item.variants} making={item.state === 'variants'}
        working={working || item.state !== 'done'} t={t} next={item.rounds?.length ?? 0}
        act={(tail, body) => void act(`${item.id}/${tail}`, tail === 'variants' ? { ...(body as object), screen: screen.name } : body)} />
    </section>}
    <div className="relative mx-auto" style={fluid ? undefined : { maxWidth: fw }}>
      <div className={cn(source && 'invisible absolute inset-0')} aria-hidden={!!source}>{preview(item, a.frame)}</div>
      {source && <div key={revision(source)}>{preview(source, b.frame)}</div>}
    </div>
    {editable && menu?.found && (!target || source) && <Edit key={menu.found.selector}
      parts={[menu.found, ...menu.parents ?? []]} at={menu.at} highlight={highlight} close={close} working={working}
      from={source} to={item} sources={sources} initial={target?.text} save={save} queued={!!queue.draft}
      existing={part => existing(target?.part ?? part)} stale={queue.stale}
      variant={element => { close(); setVariant(element) }} pin={width || screen.size ? () => { close(); annotate(menu.pin) } : undefined}
      take={(part, from, text) => { close(); setTarget({ part, from: revision(from), text }) }} />}
  </>
}

function Edit({ parts, at, highlight, close, working, from, to, sources, initial, save, take, queued, existing, stale, variant, pin }: {
  variant: (element: VariantElement) => void; pin?: () => void
  queued: boolean; existing: (part: Found) => QueuedEdit | undefined; stale: boolean
  parts: Found[]; at: { x: number; y: number }; highlight: (i: number) => void; close: () => void
  working: boolean; from?: Item; to: Item; sources: Item[]; initial?: string
  save: (part: Found, text: string, reserve: boolean) => Promise<boolean>; take: (part: Found, from: Item, text: string) => void
}) {
  const layer = useContext(Layer)
  const [text, setText] = useState(initial ?? existing(parts[0])?.note ?? '')
  const [index, setIndex] = useState(0)
  const [failed, setFailed] = useState(false)
  const sending = useRef(false)
  const part = parts[index]
  const old = existing(part)
  const disabled = stale || working || (!from && !old?.take && !text.trim())
  const submit = async (reserve: boolean) => {
    if (sending.current || disabled) return
    sending.current = true
    try { setFailed(!await save(part, text.trim(), reserve)) } finally { sending.current = false }
  }
  return <Popover.Root open modal onOpenChange={open => { if (!open) close() }}>
    <Popover.Portal container={layer ?? undefined}>
      <Popover.Positioner positionMethod="fixed" anchor={{ getBoundingClientRect: () => new DOMRect(at.x, at.y) }}
        side="top" align="start" sideOffset={28} collisionPadding={8} className="z-50">
        <Popover.Popup data-ui-edit="" aria-label="부분 수정"
          className="max-h-[calc(100dvh-16px)] w-96 max-w-[calc(100vw-16px)] overflow-y-auto rounded-xl border border-border bg-popover text-foreground shadow-xl">
          <form className="space-y-3 p-3" onSubmit={e => { e.preventDefault(); void submit(queued) }}>
            <div className="flex items-center justify-between text-sm font-semibold">
              {from ? `${letter(from.id)}에서 가져올 부분` : `후보 ${letter(to.id)} · 부분 수정`}
              <Popover.Close render={<Btn tone="ghost" aria-label="닫기" />}><X size={15} /></Popover.Close>
            </div>
            <select aria-label="선택 범위" value={index} onChange={e => {
              const next = +e.target.value
              if (!from) setText(existing(parts[next])?.note ?? (old ? '' : text))
              setIndex(next); highlight(next)
            }}
              className="w-full rounded-md border border-input bg-background px-2 py-1.5 text-[13px]">
              {parts.map((p, i) => <option key={i} value={i}>{i > 0 && `상위 ${i} · `}{partLabel(p)}</option>)}
            </select>
            <Textarea aria-label="수정 요청" className="max-h-36 resize-none bg-background dark:bg-background"
              rows={2} maxLength={1500} value={text} onChange={e => setText(e.target.value)}
              placeholder={from ? '추가로 바꿀 점 (선택)' : '어떻게 바꿀까요?'} />
            {!from && !queued && <details className="text-[13px]">
              <summary className="cursor-pointer text-muted-foreground">다른 수정 방법</summary>
              <div className="mt-1 flex flex-wrap gap-1">
                <Btn tone="ghost" disabled={working} onClick={() => variant(part)}>이 요소를 세 가지로</Btn>
                {part.run && <Btn tone="ghost" disabled={working} onClick={() => variant({ ...part, whole: true })}>이 목록 전체를 세 가지로</Btn>}
                {pin && <Btn tone="ghost" disabled={working} onClick={pin}>여기에 핀 찍기</Btn>}
              </div>
            </details>}
            {stale && <p role="alert" className="text-sm text-destructive">이전 회차의 예약을 먼저 정리하세요.</p>}
            {failed && <p role="alert" className="text-sm text-destructive">요청을 보내지 못했습니다. 현재 회차와 선택 범위를 확인하세요.</p>}
            <div className="flex flex-wrap items-center justify-end gap-2">
              {!from && !!sources.length && <div className="mr-auto flex flex-wrap gap-1">
                {sources.map(i => <Btn tone="ghost" className="h-8" key={i.id} disabled={working || stale} onClick={() => take(part, i, text)}>
                  여기를 {letter(i.id)}로</Btn>)}
              </div>}
              <Btn tone={queued ? 'primary' : 'plain'} className="h-8" disabled={disabled} onClick={() => void submit(true)}>
                <ListPlus size={15} />{old ? '예약 변경' : '수정 예약'}</Btn>
              {!queued && <Btn type="submit" tone="primary" className="h-8" disabled={disabled}>
                {from ? `${letter(from.id)}에서 ${letter(to.id)}로 가져오기` : '바로 수정'}</Btn>}
            </div>
          </form>
        </Popover.Popup>
      </Popover.Positioner>
    </Popover.Portal>
  </Popover.Root>
}
