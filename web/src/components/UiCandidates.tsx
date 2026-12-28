import { useState, type ReactNode } from 'react'
import { ActionMarks } from '@/components/UiActionMarks'
import { Btn } from '@/components/Modal'
import { Compare, diffTitle, measured } from '@/components/UiCompare'
import { DEPTH_NAME, tierCounts, type WorkerControl, type Run, type Screen as Diagnosed } from '@/components/UiImprove'
import { ProblemNote, Progress, Seg, ShotButton, Spinner, card, heading, type Shot, type Step } from '@/components/UiKit'
import { type Variants } from '@/components/UiLive'
import { PC } from '@/components/UiRatio'
import { Studio } from '@/components/UiStudio'
import { Result } from '@/components/UiResult'
import { type Pin } from '@/components/UiRevise'
import { useChanged, useImage, type Target } from '@/lib/uiDiff'
import { interactive, type Live } from '@/lib/uiLive'
import { cn } from '@/lib/utils'

// `tool/main/ui_candidates.py`: one screen's candidates, each on its own branch from the diagnosis's base commit.
type Tier = 'floor' | 'reflex' | 'finish'
type Finding = { source: string; tier: Tier; what: string; label?: string; rule?: string; widths: number[] }
// `take`: one part of another candidate brought into this one (`tool/main/ui_refine.py` `take_of`).
type Request = { text: string; pins: Pin[]; targets?: Target[]; drawn?: string[]; back?: number; batch_id?: string
  linked?: boolean; inherited?: string[]; conflicts?: string[]
  take?: { source: number; part: string; screen?: string }; screen?: string; scope?: 'current' | 'all' | 'problems' }
/** A request in one line, for a round in the making or one looked back on. */
export const asked = (r: Request, t?: (s: string) => string, showScreen = true) =>
  [r.batch_id && `예약 ${r.targets?.length}건 일괄 수정`, r.take && `후보 ${letter(r.take.source)}에서 가져오기${showScreen && r.take.screen ? ` (${t ? t(r.take.screen) : r.take.screen})` : ''} · ${r.take.part}`, r.text]
    .filter(Boolean).join(' — ') || '핀과 우클릭만'
// A round is a checkpoint: the build is round 0, each request the next, every one a commit with its own shots.
// `views`: each picked screen as the candidate left it; one from before several screens has only the top `shots`.
// `fates` (`tool/main/ui_refine.py`): the actions it dropped and folded, and the lines of text it left out.
export type Fates = { dropped: string[]; folded: string[]; lines: number }
type View = { shots: Record<string, string>; findings: Finding[]; fates?: Fates; mockup?: string }
export type Composition = { system: number; screens: Record<string, number>; phones?: Record<string, number>; notes?: Record<string, string> }
type Design = { composition?: Composition; consistency?: { anchor: string; repaired?: boolean; shell_screens?: string[]
  issues: { severity: 'warning' | 'critical'; screen: string; width: number; kind: string; detail: string }[] } }
export type Round = Design & { n: number; commit?: string; mockups?: Record<string, string>; summary: string; label?: string; answers: number[]; request: Request | null
  shots: Record<string, string>; findings: Finding[]; files: string[]; structural: string[]; views?: Record<string, View>; problems?: string[] }
// A composition concept: its idea, its PC and phone layouts, and the original pages it draws on, shot by the server.
export type Concept = { name: string; label: string; line: string; pc: string; phone: string
  interaction_archetype?: string; analogy_domain?: string; structural_transfer?: string
  references?: { url: string; take: string; shots?: Record<string, string>; fault?: string }[] }
export type StudioProgress = {
  stage: 'keystone' | 'polish' | 'fanout' | 'gate' | 'repair' | 'done'
  keystone?: string
  waiting?: boolean
  screens_done?: number
  screens_total?: number
  completed_screens?: Record<string, string>
  draft_html?: string
  polished?: boolean
  repaired?: boolean
  impeccable_status?: 'done' | 'unavailable' | 'failed' | 'timeout'
}
export type Item = Design & { id: number; preset: string; brief: string; concept?: Concept; studio?: StudioProgress
  state: 'queued' | 'built' | 'repair' | 'revise' | 'restore' | 'rebuild' | 'variants' | 'done' | 'dropped' | 'sync_system'
  repairs: number; commit?: string; branch?: string; summary?: string; label?: string; aim?: string
  answers?: number[]; problems?: string[]; mockups?: Record<string, string>; visual_review?: boolean
  shots?: Record<string, string>; findings?: Finding[]; files?: string[]; structural?: string[]; reverted?: string[]
  request?: Request; rounds?: Round[]; since?: number; variants?: Variants | null; views?: Record<string, View>
  mix?: number[] }   // `mix`: built from these two candidates
// `screens`: the screens picked together, every candidate changing them all; a run from before has one `screen`.
// `adopted`: the candidate that became an ordinary task, and the task that reverts it once merged.
export type Candidates = { screens?: string[]; screen?: string; depth: string; identity: string; label?: string; items: Item[]
  progressive?: boolean; direct?: boolean
  purposes?: { screen: string; purpose: string; typed?: boolean }[]; hold?: string; concepts?: Concept[]; marks?: Record<string, string>
  ai_marks?: Record<string, string>; mark_reasons?: Record<string, string>
  adopted?: { id: number; task: string; revert?: string }; focus?: number | null }   // Initial candidate in the studio
export type Act = (path: string, body?: unknown, method?: string) => Promise<boolean>   // true: it went through

const PRESET: Record<string, string> = { hierarchy: '위계', layout: '배치', typography: '글꼴 체계',
  colour: '색 전략', density: '밀도', decomposition: '구조 나누기', quieter: '차분하게', bolder: '과감하게',
  distill: '덜어내기', typeset: '조판 다듬기', concept: '새 구성' }
/** A candidate as the person names it: A, B, C by its number. */
export const letter = (id: number) => String.fromCharCode(64 + id)
/** What a candidate builds: its concept's name, the two it mixes, or the axis a candidate from before took. */
export const named = (item: Item) => item.preset === 'compose' && item.composition
  ? `조합 (${letter(item.composition.system)} 기준)` : item.concept?.name
  ?? (item.mix ? `${item.mix.map(letter).join(' + ')} 섞기` : PRESET[item.preset] ?? item.preset)
/** A reference page as named on the card: its site, without `www.`. */
export const site = (url: string) => { try { return new URL(url).hostname.replace(/^www\./, '') } catch { return url } }

/** What a person can do on a screen, found by any of its keys, and where it sits now; the run marks each keep,
 * hide or drop. */
export type Action = { id: number; do: string; keys: string[]; where?: string }
// Each depth: what it holds, and what it changes.
const DEPTHS: [string, string, string][] = [
  ['polish', '색·글꼴·구성 유지', '발견된 문제만 고친다. 구성이 틀렸으면 다시 짜기를 권한다.'],
  ['recompose', '색 팔레트만 유지', '배치·글꼴·간격·구성을 새로 짜고 덜 쓰는 것은 접는다.'],
  ['fresh', '목적 한 줄만 유지', '색·글꼴·구성 모두 백지에서 새로 짠다.']]
const HOLD: Record<string, string> = { polish: '지금 화면의 생김새(색·글꼴 체계·컴포넌트)를 지키고 발견된 곳만 고친다.',
  recompose: '색 팔레트만 고정. 배치·글꼴·간격·구성은 자유롭게 바뀐다.', fresh: '화면의 목적 한 줄만 지킨다. 나머지는 모두 새로.' }

export type OneshotUiBridge = { reopenBoard: () => void; adopt: (cid: number) => Promise<boolean> }

/** The stages after screen selection: direction, studio and implementation. */
export function Stages({ worker, run, screens, working, onAct, t, live, onLive, onOpen, report, oneshot, korean }: {
  worker: WorkerControl; run: Run; screens: Diagnosed[]; working: boolean; onAct: Act; t: (s: string) => string
  live: Live; onLive: (path: string) => void; onOpen?: (sid: string) => void; report: ReactNode; korean: boolean
  oneshot?: OneshotUiBridge
}) {
  const c = run.candidates!
  const path = `/api/ui/runs/${run.id}`
  const [selected, setSelected] = useState('')
  const [width, setWidth] = useState(0)
  const position = { selected, setSelected, width, setWidth }
  if (run.phase === 'depth') return <DepthStage screens={screens} working={working || run.state !== 'waiting'} t={t} report={report}
    onPick={(depth, direct) => void onAct(`${path}/candidates/depth`, { depth, direct }, 'PUT')}
    onBack={() => void onAct(`${path}/back`, { to: 'confirm' })} />
  if (run.phase === 'identity') return <Finding run={run} />
  if (run.phase === 'presets' && c.concepts) return <Direction key={`${path}:${run.at?.presets ?? ''}`} path={path} candidates={c} screens={screens}
    working={working || run.state !== 'waiting'} t={t} act={(tail, body, method) => onAct(`${path}/candidates/${tail}`, body, method)}
    onConfirm={(marks) => void onAct(`${path}/candidates/concepts`, { marks, progressive: true })}
    backLabel={oneshot ? '← 기능 보드 다시 열기' : '← 깊이 다시 고르기'}
    onBack={() => oneshot ? void oneshot.reopenBoard() : void onAct(`${path}/back`, { to: 'depth' })} />
  const done = run.state === 'done'
  const shown = c.items.find((i) => i.state !== 'dropped' && i.id === (c.adopted?.id ?? c.focus))
  if (c.adopted && shown) return <>
    {run.implementation && <Result key={run.implementation} run={run} head={run.implementation} screens={screens}
      working={working} live={live} onLive={onLive} onAct={onAct} t={t} />}
    <Apply worker={worker} run={run} item={shown} screens={screens} working={working} onAct={onAct} t={t} onOpen={onOpen} />
  </>
  // The base moved under the candidates' files: adopting and revising wait for the candidates to move onto it.
  const stale = done && run.stale && <div role="alert" className="flex flex-wrap items-center gap-3 rounded-lg border border-wait/50 bg-wait/10 p-3 text-[12.5px]">
    <span className="min-w-0 flex-1">기준 브랜치에서 후보가 고친 파일이 바뀌었다 — {run.stale.files.join(', ')}</span>
    <Btn tone="primary" disabled={working} onClick={() => void onAct(`${path}/rebuild`)}>최신에서 다시 만들기</Btn></div>
  const compare = (go: (id: number) => void, queued?: (i: Item) => boolean) => <Compare run={run} screens={screens}
    open={done} working={working} korean={korean} queued={queued}
    sync={(id, anchor_screen) => void onAct(`${path}/candidates/${id}/sync-system`, { anchor_screen })}
    go={go} drop={(id) => void onAct(`${path}/candidates/${id}/drop`)}
    more={() => void onAct(`${path}/candidates/more`)}
    compose={(body) => void onAct(`${path}/candidates/compose`, body)}
    mix={(ids) => void onAct(`${path}/candidates/mix`, { ids })} />
  return <>{stale}{interactive(c) || shown
    ? <Studio key={c.focus} run={run} screens={screens} working={working} t={t} worker={worker} oneshot={oneshot}
        live={live} onLive={onLive} {...position} act={(tail, body) => onAct(`${path}/candidates/${tail}`, body)}>{compare}</Studio>
    : compare(id => void onAct(`${path}/candidates/focus`, { id }, 'PUT'))}</>
}

/** Stage 2, first: the critic's verdict on each picked screen's composition, then how deep to go. */
function DepthStage({ screens, working, t, report, onPick, onBack }: {
  screens: Diagnosed[]; working: boolean; t: (s: string) => string; report: ReactNode
  onPick: (depth: string, direct?: boolean) => void; onBack: () => void
}) {
  const wrong = screens.some((s) => s.composition?.wrong)
  const advised = wrong ? 'recompose' : 'polish'
  const [depth, setDepth] = useState(advised)
  return <>
    <details className={card}>
      <summary className={cn(heading, 'cursor-pointer')}>비평 구성 판정 · {screens.length}개 화면과 상태</summary>
      <dl className="mt-2 grid grid-cols-[auto_auto_1fr] items-baseline gap-x-3 gap-y-2">
        {screens.map((s) => s.composition && <div key={s.name} className="contents">
          <dt className="font-semibold">{t(s.name)}</dt>
          <dd><span className={cn('rounded px-1.5 py-0.5 text-[11.5px]', s.composition.wrong
            ? 'bg-destructive/15 text-destructive' : 'bg-added/15 text-added')}>{s.composition.wrong ? '구성 틀림' : '구성 괜찮음'}</span></dd>
          <dd className="min-w-0"><Said line={t(s.composition.label)} more={[t(s.composition.why)]} /></dd>
        </div>)}
      </dl>
      <details className="mt-3 rounded-md border border-border px-3 py-2">
        <summary className="cursor-pointer text-muted-foreground">진단 발견 전체 ({tierCounts(screens.flatMap((s) => s.findings))})</summary>
        {report}</details>
    </details>
    <h3 className={heading}>바꾸는 깊이</h3>
    <div role="radiogroup" aria-label="바꾸는 깊이" className="grid gap-3 @3xl:grid-cols-3">
      {DEPTHS.map(([k, hold, what]) => <button key={k} type="button" role="radio" aria-checked={depth === k} disabled={working}
        onClick={() => setDepth(k)} className={cn(card, 'flex flex-col justify-start text-left', depth === k ? 'border-primary ring-1 ring-primary' : 'hover:border-primary/50')}>
        <div className="flex items-center gap-2 font-heading text-[14px] font-semibold">{DEPTH_NAME[k]}
          {k === advised && <span className="rounded bg-added/15 px-1.5 text-[11px] font-normal text-added">추천</span>}</div>
        <div className="mt-1 text-primary">{hold}</div>
        <div className="mt-2 text-muted-foreground">{what}</div>
      </button>)}
    </div>
    <div className="flex flex-wrap items-center gap-3">
      <Btn tone="ghost" disabled={working} onClick={onBack}>← 화면 다시 고르기</Btn>
      <span className="grow" />
      <Btn disabled={working} onClick={() => onPick(depth)}>{DEPTH_NAME[depth]}로 방향 잡기 →</Btn>
      <Btn tone="primary" disabled={working} onClick={() => onPick(depth, true)}>대표 화면으로 후보 먼저 보기 →</Btn>
    </div>
  </>
}

/** Stage 2 while the concept turn runs: its steps, and what the depth holds meanwhile. */
function Finding({ run }: { run: Run }) {
  const c = run.candidates!
  const phase = run.live?.phase ?? ''
  const reference = /^reference (\S+)/.exec(phase)?.[1]
  const retryRef = /^reference:retry (\S+)/.exec(phase)?.[1]
  const reviewing = !!retryRef || /^identity:(review|verify)\b/.test(phase)
  const rows: Step[] = c.direct ? [
    { label: '첫 화면과 주요 작업에 맞춰 두 가지 구성 설계', state: 'now' },
    { label: '바로 눌러볼 수 있는 대표 화면 제작', state: 'wait' },
  ] : [
    { label: '화면 목적과 상호작용 원형 분석, 서로 다른 구성 2개 탐색', state: reference || reviewing ? 'done' : 'now' },
    { label: reference ? `참고 사이트 PC·휴대폰 촬영 · ${site(reference)}` : '참고 사이트 PC·휴대폰 촬영',
      state: reviewing ? 'done' : reference ? 'now' : 'wait' },
    { label: retryRef ? `교체 참고 사이트 PC·휴대폰 촬영 · ${site(retryRef)}` : '촬영한 참고 화면을 검토하고 구성에 맞는 사이트 선별',
      state: reviewing ? 'now' : 'wait' },
    { label: '방향 확인', state: 'wait' }]
  return <>
    <div className="grid gap-4 @3xl:grid-cols-2">
      <div className={card}><div className={heading}>방향 찾기 진행</div><div className="mt-2"><Progress rows={rows} /></div>
        {run.live?.last && !reference && !reviewing && <p className="mt-2 truncate font-mono text-[11px] text-faint" title={run.live.last}>{run.live.last}</p>}</div>
      <div className={card}><div className={heading}>{DEPTH_NAME[c.depth] ?? c.depth} 유지 기준</div>
        <p className="mt-2">{HOLD[c.depth] ?? ''}</p>
        <p className="mt-1 text-muted-foreground">약관·동의 문구와 테스트가 읽는 요소는 깊이와 상관없이 항상 그대로다.</p></div>
    </div>
  </>
}

/** Stage 2, last: each screen's purpose, the actions' marks, and the two concepts with their references. */
function Direction({ path, candidates, screens, working, t, act, onConfirm, onBack, backLabel = '← 깊이 다시 고르기' }: {
  path: string; candidates: Candidates; screens: Diagnosed[]; working: boolean; t: (s: string) => string
  act: Act   // under the run's `candidates/`
  onConfirm: (marks?: Record<string, string>) => void; onBack: () => void; backLabel?: string
}) {
  const listed = screens.filter((s) => s.composition?.actions?.length)
  const [marks, setMarks] = useState<Record<string, string>>(() => Object.fromEntries(
    listed.flatMap(s => s.composition!.actions!.map(a => [a.id, candidates.marks?.[a.id] ?? 'keep']))))
  const concepts = candidates.concepts ?? []
  return <>
    <div className={card}>
      <div className={heading}>화면 목적</div>
      <dl className="mt-2 grid grid-cols-[auto_1fr] items-baseline gap-x-6 gap-y-2">{(candidates.purposes ?? []).map((p) =>
        <PurposeRow key={p.screen} screen={p.screen} purpose={p.purpose} t={t} working={working}
          save={(purpose) => act('purpose', { screen: p.screen, purpose }, 'PUT')} />)}</dl>
      {candidates.hold && <p className="mt-3 border-l-2 border-primary/60 pl-3 text-muted-foreground">
        {DEPTH_NAME[candidates.depth] ?? candidates.depth} · 유지: {t(candidates.hold)}</p>}
    </div>
    {candidates.marks && listed.length > 0 && <ActionMarks path={path} candidates={candidates}
      screens={listed} marks={marks} setMarks={setMarks} working={working} t={t} />}
    <h3 className={heading}>서로 다른 구성 {concepts.length}개와 참고 사이트</h3>
    <div className="grid gap-4 @4xl:grid-cols-2">{concepts.map((c, n) => <ConceptCard key={c.name} concept={c}
      title={`후보 ${letter(n + 1)} · ${c.name}`} t={t} />)}</div>
    <AddReference concepts={concepts} working={working} add={(url, concept) => act('references', { url, concept })} />
    <div className="flex flex-wrap items-center gap-3">
      <Btn tone="ghost" disabled={working} onClick={onBack}>{backLabel}</Btn>
      <span className="grow" />
      <Btn tone="primary" disabled={working} onClick={() => onConfirm(candidates.marks ? marks : undefined)}>
        후보 {concepts.length}개 만들기 →</Btn>
    </div>
  </>
}

const field = 'min-w-0 flex-1 rounded-md border border-input bg-background px-2 py-1'

/** A screen's purpose line, which every builder keeps, corrected in place. */
function PurposeRow({ screen, purpose, t, working, save }: {
  screen: string; purpose: string; t: (s: string) => string; working: boolean; save: (purpose: string) => Promise<boolean>
}) {
  const [text, setText] = useState<string | null>(null)
  return <div className="contents">
    <dt className="font-semibold">{t(screen)}</dt>
    <dd className="flex min-w-0 items-center gap-2">{text === null ? <>
      <span className="min-w-0 flex-1">{t(purpose)}</span>
      <Btn tone="ghost" disabled={working} onClick={() => setText(purpose)}>✎ 고치기</Btn></>
      : <form className="flex min-w-0 flex-1 items-center gap-2"
        onSubmit={(e) => { e.preventDefault(); void save(text.trim()).then((ok) => ok && setText(null)) }}>
        <input aria-label={`${t(screen)} 목적`} value={text} maxLength={300} autoFocus
          onChange={(e) => setText(e.target.value)} className={field} />
        <Btn type="submit" tone="primary" disabled={working || !text.trim()}>저장</Btn>
        <Btn tone="ghost" onClick={() => setText(null)}>취소</Btn></form>}</dd>
  </div>
}

/** A reference site of the person's own, shot and added to one concept. */
function AddReference({ concepts, working, add }: {
  concepts: Concept[]; working: boolean; add: (url: string, concept: number) => Promise<boolean>
}) {
  const [url, setUrl] = useState('')
  const [at, setAt] = useState(0)
  const [shooting, setShooting] = useState(false)
  return <details className={card}>
    <summary className="cursor-pointer text-muted-foreground">참고 사이트 직접 추가</summary>
    <form className="mt-3 flex flex-wrap items-center gap-2" onSubmit={(e) => {
      e.preventDefault(); setShooting(true)
      void add(url.trim(), at).then((ok) => ok && setUrl('')).finally(() => setShooting(false))
    }}>
      {concepts.length > 1 && <Seg label="더할 구성" value={at} onChange={setAt}
        options={concepts.map((c, n) => [n, `후보 ${letter(n + 1)} · ${c.name}`])} />}
      <input type="url" aria-label="참고 사이트 주소" placeholder="https://example.com/settings" value={url}
        onChange={(e) => setUrl(e.target.value)} className={field} />
      <Btn type="submit" disabled={working || !/^https?:\/\/\S+$/.test(url.trim())}>
        {shooting ? <><Spinner />찍는 중</> : '촬영해서 추가'}</Btn>
    </form>
  </details>
}

/** One concept: its idea, its PC and phone layouts, and its reference pages, each opening large. */
export function ConceptCard({ concept, title, t }: { concept: Concept; title: ReactNode; t: (s: string) => string }) {
  const references = concept.references ?? []
  const group: Shot[] = references.map((r) => ({ title: site(r.url), sub: t(r.take), shots: r.shots ?? {} }))
  return <section className={card}>
    <h4 className={heading}>{title}</h4>
    {concept.analogy_domain && <span className="inline-block rounded bg-muted px-2 py-1 text-xs">영감 영역 · {t(concept.analogy_domain)}</span>}
    <Said line={t(concept.label)} more={[t(concept.line),
      concept.interaction_archetype ? `상호작용 원형 · ${t(concept.interaction_archetype)}` : '',
      concept.structural_transfer ? `가져올 구조 · ${t(concept.structural_transfer)}` : '']} />
    <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-muted-foreground">
      <dt className="text-faint">PC</dt><dd>{t(concept.pc)}</dd><dt className="text-faint">휴대폰</dt><dd>{t(concept.phone)}</dd></dl>
    {references.length === 0 && <p className="mt-3 text-sm text-muted-foreground">
      참고 사이트 없이 구조 원리 중심으로 구성합니다. 원하면 아래에서 참고 사이트를 직접 추가할 수 있습니다.</p>}
    {references.length > 0 && <div className="mt-3 grid grid-cols-2 gap-3">{references.map((r, i) =>
      <div key={r.url} className="min-w-0">
        <ShotButton group={group} index={i} width={PC}>
          {r.fault ? <ProblemNote problems={[`찍지 못했다 — ${r.fault}`]} className="text-left text-destructive" /> : undefined}
        </ShotButton>
        <a href={r.url} target="_blank" rel="noreferrer" className="mt-1 block truncate font-semibold hover:underline">{site(r.url)}</a>
        <div className="text-[12px] text-muted-foreground">{t(r.take)}</div>
      </div>)}</div>}
  </section>
}

/** One plain line for the person, the agent's long text folded under it. */
export function Said({ line, more }: { line: string; more: string[] }) {
  const rest = more.filter(Boolean)
  return <div>
    <div>{line || rest.join(' — ')}</div>
    {line && rest.length > 0 && <details className="text-muted-foreground">
      <summary className="cursor-pointer text-[11.5px]">자세히</summary>
      {rest.map((r) => <p key={r} className="mt-1">{r}</p>)}
    </details>}
  </div>
}

/** The picked screens' names, in the order picked. */
export const namesOf = (c?: Candidates) => c?.screens ?? (c?.screen ? [c.screen] : [])

/** A candidate's (or a round's) view of one picked screen; one from before several screens holds the first's. */
export const viewOf = (x: Round | Item, name: string, first: string): Partial<View> | undefined =>
  x.views?.[name] ?? (name === first && (!x.mockups || x.mockups[name]) ? { shots: x.shots, findings: x.findings } : undefined)

// The task's states in order (`tool/main/work.py`): where the apply stage's steps stand.
const AFTER_PR = /^(PR #|리뷰|고치는 중|머지)/
const AFTER_REVIEW = /^머지/
const hhmm = (ts?: number) => ts ? new Date(ts * 1000).toTimeString().slice(0, 5) : undefined

/** Stage 5: the adopted candidate as an ordinary task — its steps from the task's own history, the way to open
 * it, and once merged the way back. */
function Apply({ worker, run, item, screens, working, onAct, t, onOpen }: {
  worker: WorkerControl
  run: Run; item: Item; screens: Diagnosed[]; working: boolean; onAct: Act; t: (s: string) => string
  onOpen?: (sid: string) => void
}) {
  const adopted = run.candidates!.adopted!
  const history = run.history ?? []
  const state = run.task ?? ''
  const first = (test: RegExp) => history.find((h) => test.test(h.state))?.ts
  const merged = state === '머지됨'
  const review = /^(리뷰|고치는 중)/.test(state)
  const rows: Step[] = [
    { label: <>작업 생성 · <span className="font-mono">{run.worktree?.split(/[\\/]/).pop() ?? adopted.task}</span></>, state: 'done',
      time: hhmm(history[0]?.ts) },
    { label: run.pr ? `PR #${run.pr}` : 'PR 열기', state: AFTER_PR.test(state) ? 'done' : state === '작업 중' ? 'now' : 'wait',
      time: hhmm(first(AFTER_PR)) },
    { label: review ? state : '리뷰', state: AFTER_REVIEW.test(state) ? 'done' : review ? 'now' : 'wait', time: hhmm(first(AFTER_REVIEW)) },
    { label: merged ? '머지 완료' : state === '머지 가능' || state === '머지 대기' ? state : '머지',
      state: merged ? 'done' : AFTER_REVIEW.test(state) ? 'now' : 'wait', time: hhmm(first(/^머지됨/)) }]
  if (state && !/^(작업 중|PR #|리뷰|고치는 중|머지)/.test(state)) rows.push({ label: state, state: 'now' })   // 멈춤, 정리됨
  if (run.reverting) rows.push({ label: `머지 되돌리기 · ${run.reverting}`, state: run.reverting === '머지됨' ? 'done' : 'now' })
  const screen = screens[0]
  const view = viewOf(item, screen.name, screen.name)
  const last = item.rounds?.[item.rounds.length - 1]
  const image = useImage()
  const [share] = useChanged([[image(screen.shots[String(PC)]), image(view?.shots?.[String(PC)])]])
  const group: Shot[] = [{ title: `적용 전 · ${t(screen.name)}`, shots: screen.shots },
    { title: `채택 시안 · ${last ? `${last.n}회차` : ''}`, shots: view?.shots ?? {} }]
  return <div className="grid gap-4 @3xl:grid-cols-2">
    <div className={card}>
      <div className={heading}>작업 진행</div>
      <div className="mt-2"><Progress rows={rows} /></div>
      <div className="mt-3 flex flex-wrap gap-2">
        {onOpen && <Btn tone="primary" onClick={() => onOpen(adopted.revert ?? adopted.task)}>
          {adopted.revert ? '되돌림 작업 열기' : '작업 열기'}</Btn>}
        {merged && !adopted.revert && <div className="w-full space-y-3">
          {worker.picker}
          <Btn tone="danger" disabled={working || !worker.value.model}
            onClick={() => void onAct(`/api/ui/runs/${run.id}/revert`, worker.value)}>머지 되돌리기</Btn>
        </div>}
      </div>
    </div>
    <div className={card}>
      <div className={heading}>적용 전 · 채택 시안</div>
      <div className="mt-2 grid grid-cols-2 gap-3">{group.map((_, i) => <div key={i} className="min-w-0">
        <div className="mb-1 text-muted-foreground">{i ? `시안${last ? ` · ${last.n}회차` : ''}` : '전'}</div>
        <ShotButton group={group} index={i} width={PC} size={screen.size} /></div>)}</div>
      <p className="mt-3 text-muted-foreground"><span title={diffTitle(share)}>바뀐 정도 {measured(share)}</span>{view?.fates && ` · 뺌 ${view.fates.dropped.length} · 접음 ${view.fates.folded.length}`}</p>
    </div>
  </div>
}

