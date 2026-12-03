import { useState } from 'react'
import { Btn } from '@/components/Modal'
import { Picture } from '@/components/Picture'
import { cn } from '@/lib/utils'

// `tool/main/ui_candidates.py`: one screen's candidates, each on its own branch from the diagnosis's base commit.
type Tier = 'floor' | 'reflex' | 'finish'
type Finding = { source: string; tier: Tier; what: string; widths: number[] }
type Screen = { name: string; path: string; shots: Record<string, string>; findings: Finding[] }
export type Item = { id: number; preset: string; brief: string; state: 'queued' | 'built' | 'repair' | 'done'
  repairs: number; commit?: string; branch?: string; summary?: string; answers?: number[]; problems?: string[]
  shots?: Record<string, string>; findings?: Finding[]; files?: string[]; structural?: string[]; reverted?: string[] }
export type Candidates = { screen: string; depth: string; identity: string; items: Item[] }
type Act = (path: string, body?: unknown, method?: string) => Promise<void>

const box = 'not-prose rounded-md border border-border bg-card p-3 text-[12.5px]'
const select = 'rounded-md border border-input bg-background px-2 py-1 text-[12.5px]'
export const PRESET: Record<string, string> = { hierarchy: '위계', layout: '배치', typography: '글꼴 체계',
  colour: '색 전략', density: '밀도', decomposition: '구조 나누기', quieter: '차분하게', bolder: '과감하게',
  distill: '덜어내기', typeset: '조판 다듬기' }
const DEPTH: Record<string, string> = { polish: '다듬기 — 발견된 것만', restyle: '스타일 — 배치는 그대로',
  full: '전면 — 구성까지' }
const STATE: Record<Item['state'], string> = { queued: '차례 기다림', built: '촬영·대조 중', repair: '고치는 중', done: '완료' }
const TIERS: [Tier, string][] = [['floor', '바닥 기준'], ['reflex', '생성형 기본값'], ['finish', '마감']]

/** Where the person picks the screen and the depth of a finished diagnosis's candidates. */
export function CandidateStart({ screens, working, onAct, runId }: {
  screens: Screen[]; working: boolean; onAct: Act; runId: string
}) {
  const [screen, setScreen] = useState(screens[0]?.name ?? '')
  const [depth, setDepth] = useState('polish')
  return <div className={box}>
    <div className="font-heading text-[13px] font-semibold">후보 만들기</div>
    <p className="mt-1 text-muted-foreground">화면 하나를 골라, 서로 다른 축 세 개로 고친 후보를 하나씩 만든다. 후보마다
      자기 브랜치에 커밋되고, 같은 폭으로 찍어 전후를 나란히 보여 준다. 프로젝트의 작업 폴더는 바뀌지 않는다.</p>
    <div className="mt-2 flex flex-wrap items-center gap-2">
      <label>화면 <select className={select} value={screen} onChange={(e) => setScreen(e.target.value)} disabled={working}>
        {screens.map((s) => <option key={s.name} value={s.name}>{s.name} · {s.path}</option>)}</select></label>
      <label>깊이 <select className={select} value={depth} onChange={(e) => setDepth(e.target.value)} disabled={working}>
        {Object.entries(DEPTH).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
      <Btn tone="primary" disabled={working || !screen}
        onClick={() => void onAct(`/api/ui/runs/${runId}/candidates`, { screen, depth })}>후보 만들기</Btn>
    </div>
  </div>
}

/** The screen's identity and its candidates, each before and after at the same width. */
export function CandidateList({ runId, done, candidates, screen, widths, working, onAct, t }: {
  runId: string; done: boolean; candidates: Candidates; screen: Screen; widths: number[]; working: boolean
  onAct: Act; t: (s: string) => string
}) {
  const unused = Object.keys(PRESET).filter((p) => !candidates.items.some((i) => i.preset === p))
  const [preset, setPreset] = useState(unused[0] ?? '')
  return <section aria-label="후보" className="space-y-3">
    <div className={box}>
      <div className="font-heading text-[13px] font-semibold">후보 · {candidates.screen}
        <span className="font-normal text-muted-foreground"> · {DEPTH[candidates.depth] ?? candidates.depth}</span></div>
      {candidates.identity
        ? <p className="mt-1">정체성 — {t(candidates.identity)}</p>
        : <p className="mt-1 text-faint">화면의 정체성과 축을 고르는 중…</p>}
      {done && unused.length > 0 && <div className="mt-2 flex flex-wrap items-center gap-2">
        <select className={select} value={preset} onChange={(e) => setPreset(e.target.value)} disabled={working}>
          {unused.map((p) => <option key={p} value={p}>{PRESET[p]} ({p})</option>)}</select>
        <Btn disabled={working || !preset}
          onClick={() => void onAct(`/api/ui/runs/${runId}/candidates/more`, { preset })}>이 축으로 하나 더</Btn>
      </div>}
    </div>
    {candidates.items.map((item) => <CandidateCard key={item.id} item={item} screen={screen} widths={widths} t={t} />)}
  </section>
}

function CandidateCard({ item, screen, widths, t }: {
  item: Item; screen: Screen; widths: number[]; t: (s: string) => string
}) {
  const [width, setWidth] = useState(widths.includes(1440) ? 1440 : widths[0])
  const before = screen.findings.filter((f) => f.source !== 'critic')
  const count = (list: Finding[], tier: Tier) => list.filter((f) => f.tier === tier).length
  return <section aria-label={`후보 ${item.id}`} className={box}>
    <div className="flex flex-wrap items-baseline gap-2">
      <h3 className="font-heading text-[14px] font-semibold">후보 {item.id} · {PRESET[item.preset] ?? item.preset}</h3>
      <span role="status" className="text-muted-foreground">{STATE[item.state]}{item.repairs > 0 && ` · 고침 ${item.repairs}번`}</span>
      {item.commit && <span className="ml-auto font-mono text-[10.5px] text-faint">{item.branch} · {item.commit.slice(0, 10)}</span>}
    </div>
    {item.brief && <p className="mt-1 text-muted-foreground">{t(item.brief)}</p>}
    {item.summary && <p className="mt-1">{t(item.summary)}</p>}
    {item.state === 'repair' && !!item.problems?.length && <ul className="mt-2 list-disc pl-5 text-wait">
      {item.problems.map((p) => <li key={p}>{p}</li>)}</ul>}
    {item.state === 'done' && item.shots && <>
      <div role="tablist" aria-label="화면 폭" className="mt-2 flex flex-wrap gap-1">
        {widths.map((w) => <button key={w} type="button" role="tab" aria-selected={w === width} onClick={() => setWidth(w)}
          className={cn('rounded-md border px-2 py-1 font-mono text-[11.5px]',
            w === width ? 'border-primary bg-primary/10' : 'border-border hover:bg-secondary')}>{w}</button>)}
      </div>
      <div role="tabpanel" className="mt-2 grid grid-cols-2 gap-2">
        {([['전', screen.shots[String(width)]], ['후', item.shots[String(width)]]] as const).map(([label, src]) =>
          <figure key={label}>{src && <Picture src={src} alt={`${screen.name} · ${width}px · ${label}`} />}
            <figcaption className="mt-1 text-faint">{label} · {width}px</figcaption></figure>)}
      </div>
      <p className="mt-2 text-faint">검사 발견 {TIERS.map(([tier, label]) =>
        `${label} ${count(before, tier)} → ${count(item.findings ?? [], tier)}`).join(' · ')}</p>
      {!!item.answers?.length && <div className="mt-2">
        <div className="font-heading text-[12px] font-semibold">답한 발견</div>
        <ul className="mt-1 list-disc pl-5">{item.answers.map((n) => screen.findings[n - 1] &&
          <li key={n}>{t(screen.findings[n - 1].what)}</li>)}</ul></div>}
      {!!item.structural?.length && <p className="mt-2 text-wait">구조 변경 — {item.structural.join(', ')}</p>}
      {!!item.reverted?.length && <p className="mt-1 text-faint">되돌린 테스트 파일 — {item.reverted.join(', ')}</p>}
      {!!item.files?.length && <p className="mt-1 font-mono text-[11.5px] text-faint">{item.files.join(' · ')}</p>}
    </>}
  </section>
}
