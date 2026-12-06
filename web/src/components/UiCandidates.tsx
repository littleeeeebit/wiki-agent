import { useState } from 'react'
import { Btn } from '@/components/Modal'
import { Picture } from '@/components/Picture'
import { Questions } from '@/components/Questions'
import { LiveView, type Variants } from '@/components/UiLive'
import { PinBoard, RevisionForm, type Pin } from '@/components/UiRevise'
import { useLive, type Live } from '@/lib/uiLive'
import { cn } from '@/lib/utils'

// `tool/main/ui_candidates.py`: one screen's candidates, each on its own branch from the diagnosis's base commit.
type Tier = 'floor' | 'reflex' | 'finish'
type Finding = { source: string; tier: Tier; what: string; label?: string; widths: number[] }
type Screen = { name: string; path: string; shots: Record<string, string>; findings: Finding[]; size?: [number, number] }
type Request = { text: string; pins: Pin[]; drawn?: string[]; back?: number }
// A round is a checkpoint: the build is round 0, each request the next, every one a commit with its own shots.
// `views`: each picked screen as the candidate left it; one from before several screens has only the top `shots`.
type View = { shots: Record<string, string>; findings: Finding[] }
type Round = { n: number; commit: string; summary: string; label?: string; answers: number[]; request: Request | null
  shots: Record<string, string>; findings: Finding[]; files: string[]; structural: string[]; views?: Record<string, View> }
export type Item = { id: number; preset: string; brief: string
  state: 'queued' | 'built' | 'repair' | 'revise' | 'restore' | 'rebuild' | 'variants' | 'done' | 'dropped'
  repairs: number; commit?: string; branch?: string; summary?: string; label?: string; aim?: string
  answers?: number[]; problems?: string[]
  shots?: Record<string, string>; findings?: Finding[]; files?: string[]; structural?: string[]; reverted?: string[]
  request?: Request; rounds?: Round[]; since?: number; variants?: Variants | null; views?: Record<string, View> }
// `screens`: the screens picked together, every candidate changing them all; a run from before has one `screen`.
// `adopted`: the candidate that became an ordinary task, and the task that reverts it once merged.
export type Candidates = { screens?: string[]; screen?: string; depth: string; identity: string; label?: string; items: Item[]
  recommended?: { axis: string; brief: string; label: string }[]
  adopted?: { id: number; task: string; revert?: string } }
type Act = (path: string, body?: unknown, method?: string) => Promise<void>

const box = 'not-prose rounded-md border border-border bg-card p-3 text-[12.5px]'
const select = 'rounded-md border border-input bg-background px-2 py-1 text-[12.5px]'
const PRESET: Record<string, string> = { hierarchy: '위계', layout: '배치', typography: '글꼴 체계',
  colour: '색 전략', density: '밀도', decomposition: '구조 나누기', quieter: '차분하게', bolder: '과감하게',
  distill: '덜어내기', typeset: '조판 다듬기' }
const DEPTH: Record<string, string> = { polish: '다듬기 — 발견된 것만', restyle: '스타일 — 배치는 그대로',
  full: '전면 — 구성까지' }
const STATE: Record<Item['state'], string> = { queued: '차례 기다림', built: '촬영·대조 중', repair: '다시 고치는 중',
  revise: '요청대로 고치는 중', restore: '지난 회차로 돌아가는 중', rebuild: '최신 기준으로 옮기는 중',
  variants: '고른 요소의 변형을 만드는 중', done: '완료',
  dropped: '버림' }
const SHOWN = 1440   // the width a question's previews compare at
const TIERS: [Tier, string][] = [['floor', '바닥 기준'], ['reflex', '생성형 기본값'], ['finish', '마감']]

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
const viewOf = (x: Round | Item, name: string, first: string): Partial<View> | undefined =>
  x.views?.[name] ?? (name === first ? { shots: x.shots, findings: x.findings } : undefined)

/** Where the person picks the screens and the depth of a finished diagnosis's candidates. */
export function CandidateStart({ screens, working, onAct, runId }: {
  screens: Screen[]; working: boolean; onAct: Act; runId: string
}) {
  const [picked, setPicked] = useState<string[]>(screens[0] ? [screens[0].name] : [])
  const [depth, setDepth] = useState('polish')
  return <div className={box}>
    <div className="font-heading text-[13px] font-semibold">후보 만들기</div>
    <p className="mt-1 text-muted-foreground">화면을 하나 이상 골라, 서로 다른 축 세 개로 고친 후보를 하나씩 만든다. 후보
      하나가 고른 화면을 함께 고친다. 후보마다 자기 브랜치에 커밋되고, 같은 폭으로 찍어 전후를 나란히 보여 준다. 프로젝트의
      작업 폴더는 바뀌지 않는다.</p>
    <div role="group" aria-label="고칠 화면" className="mt-2 flex flex-wrap gap-x-3 gap-y-1">
      {screens.map((s) => <label key={s.name} className="flex items-center gap-1">
        <input type="checkbox" checked={picked.includes(s.name)} disabled={working}
          onChange={() => setPicked((p) => p.includes(s.name) ? p.filter((n) => n !== s.name) : [...p, s.name])} />
        {s.name} <span className="font-mono text-faint">{s.path}</span></label>)}
    </div>
    <div className="mt-2 flex flex-wrap items-center gap-2">
      <label>깊이 <select className={select} value={depth} onChange={(e) => setDepth(e.target.value)} disabled={working}>
        {Object.entries(DEPTH).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
      <Btn tone="primary" disabled={working || !picked.length}
        onClick={() => void onAct(`/api/ui/runs/${runId}/candidates`, { screens: picked, depth })}>후보 만들기</Btn>
    </div>
  </div>
}

/** The picked screens' identity and their candidates, each before and after at the same width. */
export function CandidateList({ runId, done, candidates, screens, widths, working, onAct, t, korean, stale, task }: {
  runId: string; done: boolean; candidates: Candidates; screens: Screen[]; widths: number[]; working: boolean
  onAct: Act; t: (s: string) => string; korean: boolean; stale?: { tip: string; files: string[] }; task?: string
}) {
  const unused = Object.keys(PRESET).filter((p) => !candidates.items.some((i) => i.preset === p))
  const [preset, setPreset] = useState(unused[0] ?? '')
  const [focus, setFocus] = useState<number | null>(null)
  const [live, onLive] = useLive()
  const adopted = candidates.adopted
  const open = done && !adopted   // the set still takes requests, rounds back, drops and an adoption
  const kept = candidates.items.filter((i) => i.state !== 'dropped')
  const finished = open && kept.length > 0 && kept.every((i) => i.state === 'done')
  const picture = (path: string | undefined, alt: string) => path ? `![${alt}](<${path.replaceAll('\\', '/')}>)` : ''
  return <section aria-label="후보" className="space-y-3">
    <div className={box}>
      <div className="font-heading text-[13px] font-semibold">후보 · {screens.map((s) => s.name).join(', ')}
        <span className="font-normal text-muted-foreground"> · {DEPTH[candidates.depth] ?? candidates.depth}</span></div>
      {candidates.identity
        ? <div className="mt-1"><Said line={t(candidates.label ?? '')} more={[t(candidates.identity)]} /></div>
        : <p className="mt-1 text-faint">화면의 정체성과 축을 고르는 중…</p>}
      {open && unused.length > 0 && <div className="mt-2 flex flex-wrap items-center gap-2">
        <select className={select} value={preset} onChange={(e) => setPreset(e.target.value)} disabled={working}>
          {unused.map((p) => <option key={p} value={p}>{PRESET[p]} ({p})</option>)}</select>
        <Btn disabled={working || !preset}
          onClick={() => void onAct(`/api/ui/runs/${runId}/candidates/more`, { preset })}>이 축으로 하나 더</Btn>
      </div>}
    </div>
    {open && stale && <div role="alert" className={cn(box, 'border-wait')}>
      <p>기준 브랜치에서 후보가 고친 파일이 바뀌었다 — {stale.files.join(', ')} ({stale.tip.slice(0, 10)}). 채택과 수정은
        최신 위로 옮긴 뒤에 한다. 옮기면 최신 화면을 다시 찍고, 후보마다 커밋을 옮겨 심고, 충돌한 후보는 다시 만든다.</p>
      <Btn tone="primary" className="mt-2" disabled={working}
        onClick={() => void onAct(`/api/ui/runs/${runId}/rebuild`)}>최신에서 다시 만들기</Btn>
    </div>}
    {adopted && <div className={box}>
      <p>후보 {adopted.id} 을(를) 채택했다 — 작업 <span className="font-mono">{adopted.task}</span>
        {task && ` · ${task}`}. 게이트, PR, 리뷰는 그 작업에서 이어진다.</p>
      {adopted.revert
        ? <p className="mt-1 text-muted-foreground">되돌림 작업 <span className="font-mono">{adopted.revert}</span></p>
        : task === '머지됨' && <Btn className="mt-2" disabled={working}
          onClick={() => void onAct(`/api/ui/runs/${runId}/revert`)}>머지 되돌리기</Btn>}
    </div>}
    {finished && <div className={box}>
      <Questions korean={korean} disabled={working} allowCustom={false} questions={[{
        header: '후보 고르기', question: '어느 후보로 갈까? 고른 후보의 카드에서 그림에 핀을 찍어 고치거나 채택한다.',
        options: kept.map((i) => ({ label: `후보 ${i.id} · ${PRESET[i.preset] ?? i.preset}`,
          description: i.label || i.summary || '', preview: screens.flatMap((s) => [
            picture(s.shots[String(SHOWN)], `${s.name} 전 · ${SHOWN}px`),
            picture(viewOf(i, s.name, screens[0].name)?.shots?.[String(SHOWN)], `${s.name} 후 · ${SHOWN}px`)]).join(' ') })) }]}
        onSubmit={(_, picks) => setFocus(kept[picks[0]?.[0] ?? -1]?.id ?? null)} />
    </div>}
    {candidates.items.map((item) => <CandidateCard key={item.id} item={item} screens={screens} widths={widths} t={t}
      focused={finished && focus === item.id} open={open} working={working}
      live={live.rid === runId && live.cid === item.id && live.state !== 'off' ? live : null}
      onLive={(on) => onLive(on ? `/api/ui/runs/${runId}/candidates/${item.id}/live` : '/api/ui/live/stop')}
      act={(tail, body) => void onAct(`/api/ui/runs/${runId}/candidates/${item.id}/${tail}`, body)} />)}
  </section>
}

function CandidateCard({ item, screens, widths, t, focused, open, working, live, onLive, act }: {
  item: Item; screens: Screen[]; widths: number[]; t: (s: string) => string; focused: boolean; open: boolean
  working: boolean; live: Live | null; onLive: (on: boolean) => void; act: (tail: string, body?: unknown) => void
}) {
  const [width, setWidth] = useState(widths.includes(SHOWN) ? SHOWN : widths[0])
  const [pins, setPins] = useState<Pin[]>([])
  const rounds = item.rounds ?? []
  const [picked, setPicked] = useState<number | null>(null)   // a round's number; none is the latest
  const [at, setAt] = useState(0)   // which picked screen the pictures, pins and live frame are on
  const screen = screens[Math.min(at, screens.length - 1)]
  const many = screens.length > 1
  const round = picked === null ? null : rounds[picked]
  const shown = round ?? item
  const view = viewOf(shown, screen.name, screens[0].name)
  const current = round ?? rounds[rounds.length - 1]
  const asked = shown.request
  const all = screens.flatMap((s) => s.findings)   // the numbers a candidate answers run across every picked screen
  const before = screen.findings.filter((f) => f.source !== 'critic')
  const count = (list: Finding[], tier: Tier) => list.filter((f) => f.tier === tier).length
  const pinning = focused && round === null
  const pair = [['before', '전', screen.shots[String(width)]], ['after', '후', view?.shots?.[String(width)]]] as const
  const pictured = ([side, label, src]: (typeof pair)[number]) => pinning
    ? <PinBoard src={src} alt={`${many ? `${screen.name} ` : ''}${label} · ${width}px`} side={side} width={width}
      screen={many ? screen.name : undefined} pins={pins} onPin={(p) => setPins([...pins, p])} />
    : src && <Picture src={src} alt={`${screen.name} · ${width}px · ${label}`} />
  // The live app opens the tab's screen: the same server, its path.
  const here = live?.url ? { ...live, url: new URL(screen.path, live.url).href } : live
  const acted = (tail: string, body?: unknown) =>
    act(tail, tail === 'variants' ? { ...(body as object), screen: screen.name } : body)
  const framed = live?.state === 'starting' || live?.state === 'ready'   // the frame stands in for the pictures
  const since = item.since ?? 0   // rounds before it stand on an older base and are kept to read only
  const label = (r: Round) => r.n === 0 ? '0 만듦' : r.request?.back !== undefined ? `${r.n} ←${r.request.back}`
    : r.n === since ? `${r.n} 옮김` : `${r.n} 수정`
  if (item.state === 'dropped') return <section aria-label={`후보 ${item.id}`} className={cn(box, 'text-faint')}>
    후보 {item.id} · {PRESET[item.preset] ?? item.preset} · 버림</section>
  return <section aria-label={`후보 ${item.id}`} className={cn(box, focused && 'border-primary')}>
    <div className="flex flex-wrap items-baseline gap-2">
      <h3 className="font-heading text-[14px] font-semibold">후보 {item.id} · {PRESET[item.preset] ?? item.preset}</h3>
      <span role="status" className="text-muted-foreground">{STATE[item.state]}{item.repairs > 0 && ` · 고침 ${item.repairs}번`}</span>
      {shown.commit && <span className="ml-auto font-mono text-[10.5px] text-faint">{item.branch} · {shown.commit.slice(0, 10)}</span>}
    </div>
    <div className="mt-1"><Said line={t((round ? round.label : item.label) || item.aim || '')}
      more={[shown.summary ? t(shown.summary) : '', item.brief ? t(item.brief) : '']} /></div>
    {item.state === 'repair' && !!item.problems?.length && <ul className="mt-2 list-disc pl-5 text-wait">
      {item.problems.map((p) => <li key={p}>{p}</li>)}</ul>}
    {rounds.length > 1 && <div role="tablist" aria-label="회차" className="mt-2 flex flex-wrap gap-1">
      {rounds.map((r) => <button key={r.n} type="button" role="tab" aria-selected={r === current}
        onClick={() => setPicked(r.n === rounds.length - 1 ? null : r.n)}
        className={cn('rounded-md border px-2 py-1 text-[11.5px]',
          r === current ? 'border-primary bg-primary/10' : 'border-border hover:bg-secondary')}>
        {label(r)}</button>)}
      {open && item.state === 'done' && round && round.n >= since && <Btn disabled={working}
        onClick={() => { act('restore', { round: round.n }); setPicked(null) }}>{round.n}회차로 돌아가기</Btn>}
    </div>}
    {asked && <div className="mt-2 text-muted-foreground">
      <div>{round ? `${round.n}회차` : '마지막'} 요청 — {asked.text || '핀만'}</div>
      {!!asked.pins.length && <ol className="list-decimal pl-5">{asked.pins.map((p, n) =>
        <li key={n}>{p.screen && `${p.screen} · `}{p.side === 'before' ? '전' : '후'} · {p.width}px — {p.note || '(메모 없음)'}</li>)}</ol>}
    </div>}
    {many && <div role="tablist" aria-label="고른 화면" className="mt-2 flex flex-wrap gap-1">
      {screens.map((s, i) => <button key={s.name} type="button" role="tab" aria-selected={s === screen} onClick={() => setAt(i)}
        className={cn('rounded-md border px-2 py-1 text-[11.5px]',
          s === screen ? 'border-primary bg-primary/10' : 'border-border hover:bg-secondary')}>{t(s.name)}</button>)}
    </div>}
    {here && <LiveView key={screen.name} live={here} widths={widths} width={width} setWidth={setWidth} size={screen.size}
      onStop={() => onLive(false)}
      before={pictured(pair[0])} variants={item.variants} making={item.state === 'variants'} working={working}
      act={acted} t={t} />}
    {item.state === 'done' && shown.shots && <>
      {!framed && <>
        <div role="tablist" aria-label="화면 폭" className="mt-2 flex flex-wrap gap-1">
          {widths.map((w) => <button key={w} type="button" role="tab" aria-selected={w === width} onClick={() => setWidth(w)}
            className={cn('rounded-md border px-2 py-1 font-mono text-[11.5px]',
              w === width ? 'border-primary bg-primary/10' : 'border-border hover:bg-secondary')}>{w}</button>)}
        </div>
        <div role="tabpanel" className="mt-2 grid grid-cols-2 gap-2">
          {pair.map((one) => <div key={one[0]}>{pictured(one)}</div>)}
        </div>
      </>}
      <p className="mt-2 text-faint">검사 발견 {TIERS.map(([tier, label]) =>
        `${label} ${count(before, tier)} → ${count(view?.findings ?? [], tier)}`).join(' · ')}</p>
      {!!shown.answers?.length && <div className="mt-2">
        <div className="font-heading text-[12px] font-semibold">답한 발견</div>
        <ul className="mt-1 list-disc pl-5">{shown.answers.map((n) => all[n - 1] &&
          <li key={n}><Said line={t(all[n - 1].label ?? '')} more={[t(all[n - 1].what)]} /></li>)}
        </ul></div>}
      {!!shown.structural?.length && <p className="mt-2 text-wait">구조 변경 — {shown.structural.join(', ')}</p>}
      {!!item.reverted?.length && <p className="mt-1 text-faint">되돌린 테스트 파일 — {item.reverted.join(', ')}</p>}
      {!!shown.files?.length && <p className="mt-1 font-mono text-[11.5px] text-faint">{shown.files.join(' · ')}</p>}
      {pinning && <RevisionForm pins={pins} setPins={setPins} working={working}
        onSend={(text) => { act('revise', { text, pins }); setPins([]) }} />}
      {open && <div className="mt-3 flex flex-wrap gap-2">
        {focused && <Btn tone="primary" disabled={working} onClick={() => act('adopt')}>이 후보 채택</Btn>}
        {focused && !live && <Btn disabled={working} title="이 후보의 작업 트리에서 개발 서버를 띄워 카드 안에 보여 준다 — 한 번에 하나"
          onClick={() => onLive(true)}>실시간 보기</Btn>}
        <Btn tone="ghost" disabled={working} onClick={() => act('drop')}>버리기</Btn>
      </div>}
    </>}
  </section>
}
