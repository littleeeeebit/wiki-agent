import { useEffect, useState } from 'react'
import { Btn, Modal } from '@/components/Modal'
import { Picture } from '@/components/Picture'
import { UiRoles, type Roles } from '@/components/UiRoles'
import { Toolbar, type Choice } from '@/components/Toolbar'
import { Stages, Said, letter, namesOf, type Action, type Candidates, type Item, type OneshotUiBridge } from '@/components/UiCandidates'
import { ProblemNote, Progress, RatioSeg, RunBar, ShotButton, Spinner, StepBar, Title, card, clock, heading, type Shot, type Step }
  from '@/components/UiKit'
import { PC, RatioTabs, brokenAt } from '@/components/UiRatio'
import { Result } from '@/components/UiResult'
import * as api from '@/lib/api'
import { useOverlayLabels } from '@/lib/overlay'
import { PictureRoot } from '@/lib/picture'
import { interactive, rootOf, useLive } from '@/lib/uiLive'
import { cn } from '@/lib/utils'

// `tool/main/ui_improve.py`: one diagnosis of one repository at one base commit.
type Tier = 'floor' | 'reflex' | 'finish'
type Finding = { source: 'audit' | 'detect' | 'page' | 'critic'; tier: Tier; what: string; widths: number[]
  rule?: string; name?: string; where?: string; fix?: string; screen?: string; label?: string }
type Mocks = Record<string, unknown>[]
type Route = { mocks?: Mocks; name: string; path: string; ready?: string; size?: [number, number]
  surface?: 'app' | 'standalone' | 'passive'; state_of?: string }
type Capture = { done?: boolean; fault?: string; picture?: string }
/** Each proposed screen shot before the pick, at PC and phone: its pictures and what the detector found there, or
 * the error its script or page met. */
type Previews = { screens: { name: string; picture?: string; pictures?: Record<string, string>; fault?: string
  parts?: Record<string, Capture>
  errors?: string[]; findings?: Finding[] }[]; fault: string }
type Profile = { backend?: { command: string; ready?: string }; mocks?: Mocks; command: string; seed?: string; setup?: string; routes: Route[]; note: string }
export type Screen = Route & { shots: Record<string, string>; findings: Finding[]; kept: Record<string, number>
  composition?: { wrong: boolean; label: string; why: string; actions?: Action[] } }
// `at`: when each phase began; `history` and `pr`: the adopted candidate's task, as the apply stage shows it.
export type Run = { id: string; state: 'running' | 'waiting' | 'stopped' | 'done'; phase: string; base?: string; branch?: string
  proposed?: Profile; previews?: Previews; profile?: Profile; screens?: Screen[]; reused_profile?: string
  diagnosis?: Record<string, Record<string, Capture>>
  roles?: Roles
  spent?: { seconds: number; calls: number; tokens: number; unknown: boolean; cache_read?: number
    by_phase?: Record<string, { calls: number; input?: number; output?: number; cache_read?: number; inclusive?: number }>
    by_role?: Partial<Record<keyof Roles, { calls: number; tokens: number }>> }
  live?: { phase: string; since?: number; last?: string; slot?: keyof Roles; model?: string; effort?: string }
  candidates?: Candidates; at?: Record<string, number>
  stale?: { tip: string; files: string[] }; task?: string; worktree?: string; pr?: number | null; reverting?: string
  implementation?: string | null
  history?: { ts: number; state: string }[]; role?: Choice; stopped?: { reason: string; detail: string } | null
  oneshot?: Record<string, unknown> }
const EMPTY: Choice = { model: '', effort: '', fast: false }
export type WorkerChoices = { savedWorker?: Choice; startChoice: Choice }
export type WorkerControl = { value: Choice; picker: React.ReactNode }

const STOP_REASON: Record<string, string> = { cancelled: '사람이 멈췄다', restart: '서버가 다시 시작됐다 — [재개] 로 잇는다' }
const PHASE: Record<string, string> = { base: '기준 커밋 잡는 중', profile: '화면 목록 찾는 중', preview: '화면 미리 찍는 중',
  confirm: '화면 고르기', shoot: '화면 촬영·자동 검사 중', critique: '비평 실행 중', depth: '깊이 고르기',
  identity: '목적·컨셉·참고 사이트 찾는 중', presets: '방향 확인', build: '후보 만드는 중', rebase: '최신 기준으로 옮기는 중',
  done: '끝' }
export const DEPTH_NAME: Record<string, string> = { polish: '다듬기', recompose: '다시 짜기', fresh: '처음부터',
  restyle: '다시 짜기', full: '처음부터' }
// A task still moving: the apply stage reads it again every few seconds.
const MOVING = /^(작업 중|PR #|리뷰|고치는 중|머지 가능|머지 대기)/

const COST_LABEL: Record<string, string> = {
  profile: '화면 탐색', 'preview:repair': '촬영 설정 보정', critique: '화면 진단', 'critique:consistency': '일관성 진단',
  identity: '설계 방향', 'identity:verify': '참고 화면 확인', 'studio:keystone': '기준 화면', 'studio:polish': '초안 보정',
  'studio:workflow': '주요 작업 화면', 'studio:fanout': '나머지 화면', 'studio:visual': '시각 검토',
  'studio:gate-repair': '검토 후 보정', variants: '변형', compose: '조합', sync_system: '스타일 동기화',
}
function Usage({ cost }: { cost: NonNullable<Run['spent']> }) {
  const rows = Object.entries(cost.by_phase ?? {})
  const inclusive = !cost.unknown && rows.reduce((n, [, row]) => n + (row.inclusive ?? 0), 0) === cost.calls
  const label = (phase: string): string => COST_LABEL[phase] ?? (phase.endsWith(':repair')
    ? `${label(phase.slice(0, -7))} 응답 보정` : phase.replace(/^build /, '후보 수정 '))
  const total = `호출 ${cost.calls}회 · ${cost.unknown ? '최소' : '총'} ${cost.tokens.toLocaleString()} 토큰`
  if (!rows.length) return <span className="text-muted-foreground">{total}
    {cost.cache_read ? ` · 캐시 읽기 ${cost.cache_read.toLocaleString()}` : ''}</span>
  return <details className="min-w-0 text-muted-foreground open:basis-full">
    <summary className="cursor-pointer tabular-nums">{total}{inclusive ? ' (캐시 포함)' : ''}</summary>
    <div className="mt-2 overflow-x-auto">
      <table className="w-full max-w-2xl text-right tabular-nums">
        <thead><tr><th className="text-left">단계</th><th>호출</th><th>입력</th><th>캐시 읽기</th><th>출력</th></tr></thead>
        <tbody>{rows.map(([phase, row]) => <tr key={phase}>
          <th className="text-left font-normal">{label(phase)}</th><td>{row.calls}</td>
          {[row.input, row.cache_read, row.output].map((n, i) => <td key={i}>{n?.toLocaleString() ?? '—'}</td>)}
        </tr>)}</tbody>
      </table>
    </div>
    <p className="mt-1">{inclusive ? `입력 중 캐시 읽기 ${(cost.cache_read ?? 0).toLocaleString()} · 캐시를 제외한 입력과 출력 ${(cost.tokens - (cost.cache_read ?? 0)).toLocaleString()} 토큰`
      : '확인된 사용량만 표시합니다. 모델마다 캐시 집계 방식이 다를 수 있습니다.'} 화면 번역은 별도 집계합니다. 실제 요금이나 한도 차감량과는 다를 수 있습니다.</p>
  </details>
}

/** Comparing, editing and approving a candidate all happen in the same studio. */
export function stepOf(run: Run): number {
  if (run.candidates?.adopted) return 3
  if (!run.candidates || ['base', 'profile', 'preview', 'confirm', 'shoot', 'critique'].includes(run.phase)) return 0
  if (['depth', 'identity', 'presets'].includes(run.phase)) return 1
  return 2
}

/** How long a phase that has ended took, from when it and the next began. */
export const took = (at: Record<string, number> | undefined, phase: string, next: string) =>
  at?.[phase] && at[next] && at[next] >= at[phase] ? clock(at[next] - at[phase]) : undefined

const TIER: Record<Tier, { label: string; note: string }> = {
  floor: { label: '바닥 기준', note: '고치기 전에는 내보내지 않는다' },
  reflex: { label: '생성형 기본값', note: '근거를 남기면 둘 수 있다' },
  finish: { label: '마감', note: '보고만 한다' },
}
const SOURCE: Record<Finding['source'], string> = { audit: '화면 품질 검사', detect: 'Impeccable', page: '화면 검사', critic: '비평' }

/** Findings counted by tier, in one line. */
export const tierCounts = (findings: { tier: string }[]) =>
  (Object.keys(TIER) as Tier[]).map((tier) => `${TIER[tier].label} ${findings.filter((f) => f.tier === tier).length}`).join(' · ')

function useRun(repo: string, onSpecs?: () => void, id?: string) {
  const [run, setRun] = useState<Run | null>()
  const [readError, setReadError] = useState('')
  const [fault, setFault] = useState('')
  const [working, setWorking] = useState(false)
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    let stale = false
    let timer: number | undefined
    const read = () => api.get('/api/ui/runs', repo)
      .then((r) => api.json<{ repo: string; runs: Run[] }>(r, '화면 진단'))
      .then((next) => {
        if (stale) return
        if (next?.repo !== repo || !Array.isArray(next.runs))
          throw new Error(`${repo}의 진단 기록을 확인하지 못했습니다.`)
        const top = next.runs.find(r => id === undefined ? !r.oneshot : r.id === id)
        setRun(top ?? null); setReadError('')
        if (top?.state === 'running' || MOVING.test(top?.reverting ?? top?.task ?? ''))
          timer = window.setTimeout(read, top?.phase === 'preview' ? 1000 : 3000)
      }).catch((err) => { if (!stale) setReadError(String(err instanceof Error ? err.message : err)) })
    void read()
    return () => { stale = true; window.clearTimeout(timer) }
  }, [repo, revision, id])
  async function act(path: string, body?: unknown, method = 'POST'): Promise<boolean> {   // true: it went through
    setWorking(true)
    try {
      await api.post(path, body, method, repo).then((r) => api.json(r, '화면 진단'))
      setFault('')
      return true
    } catch (err) { setFault(String(err instanceof Error ? err.message : err)); return false }
    finally {
      setWorking(false); setRevision((n) => n + 1)
      if (/\/(adopt|revert|feedback)$/.test(path)) onSpecs?.()
    }
  }
  const notice = <>
    {fault && <p role="alert" className="whitespace-pre-wrap break-words text-destructive">{fault}</p>}
    {readError && <div role="alert" className="flex flex-wrap items-center gap-3">
      <span className="whitespace-pre-wrap break-words text-destructive">{readError}</span>
      <Btn disabled={working} onClick={() => setRevision(n => n + 1)}>기록 다시 읽기</Btn>
    </div>}
    {run === undefined && !readError && <p role="status" className="text-faint">진단 기록을 읽는 중…</p>}
  </>
  return { run, notice, working, act }
}

const selectedScreens = (run: Run) => run.candidates
  ? namesOf(run.candidates).flatMap(n => run.screens?.filter(s => s.name === n) ?? []) : run.screens ?? []

/** A browser can join the desktop's live result, never launch a project from a URL. */
export function ResultWindow({ repo, query }: { repo: string; query: URLSearchParams }) {
  useEffect(() => { api.claim(repo) }, [repo])
  const { run, notice, working, act } = useRun(repo, undefined, query.get('run') ?? '')
  const [live] = useLive()
  const screens = run && selectedScreens(run)
  const index = Number(query.get('screen'))
  return <main className="@container h-dvh space-y-4 overflow-auto p-5">
    <h1 className={heading}>{repo} · 화면 개선</h1>
    {notice}
    {run !== undefined && (run?.implementation && run.implementation === query.get('head') && screens?.[index]
      ? <Result run={run} head={run.implementation} screens={screens} working={working} live={live}
          onAct={act} t={s => s} initialScreen={index} initialWidth={Number(query.get('width'))} />
      : <p role="alert">구현 결과가 바뀌었습니다. 앱에서 최신 화면을 열어 주세요.</p>)}
  </main>
}

/** The `[화면 개선]` focus: who comes here wants to pick screens, see two bold candidates for them, refine one and
 *  apply it. Nothing here edits the project until a candidate is applied. */
export function UiSurvey({ worker, repo, korean, busy, options, onOpen, onSpecs }: {
  worker: WorkerChoices
  repo: string; korean: boolean; busy: boolean; options: api.Options | null
  onOpen?: (sid: string) => void   // opens the adopted candidate's task
  onSpecs?: () => void   // reads the task list again, once an adoption or a revert has made a task
}) {
  const { run: latest, notice, working, act } = useRun(repo, onSpecs)
  const [manual, setWorker] = useState<Choice>()
  const choice = manual ?? (worker.savedWorker?.model ? worker.savedWorker : worker.startChoice.model ? worker.startChoice : EMPTY)
  const [fresh, setFresh] = useState(false)   // the start card asked for over a finished run
  const [rediscover, setRediscover] = useState(false)
  const control = {
    value: { fast: false, ...choice },
    picker: <fieldset className="min-w-0 space-y-2 [&_[role=combobox]]:min-w-32">
      <legend className={heading}>구현 워커 모델</legend>
      <Toolbar value={choice} options={options} busy={working} showFast onChange={setWorker} />
      {!choice.model && <p className="text-wait">구현에 쓸 워커 모델을 먼저 고르세요.</p>}
    </fieldset>,
  }
  const open = latest && (latest.state === 'running' || latest.state === 'waiting')
  const starting = !latest || (fresh && !open)
  return <PictureRoot.Provider value={repo}><div className="mb-5 space-y-4">
    {notice}
    {latest !== undefined && starting && <section aria-label="화면 개선" className="@container diagnosis survey-setup">
      <Title text="화면 개선" line={`${repo}의 화면을 캡처해 개선할 곳을 찾습니다. 진단 중에는 파일을 변경하지 않습니다.`} />
      <StepBar at={0} notes={['화면 선택', '개선 목표', '비교·수정', '작업과 PR']} />
      <UiRoles key={`${repo}:${latest?.id ?? 'none'}`} run={latest ?? undefined} options={options} busy={busy || working} submit="화면 진단 시작"
        onCancel={latest ? () => setFresh(false) : undefined}
        onSave={async roles => {
          const saved = await act('/api/ui/runs', { request_id: crypto.randomUUID(), role: roles.main, roles, rediscover })
          if (saved) setFresh(false)
          return saved
        }}>
        {latest && <label className="flex items-center gap-2">
          <input type="checkbox" checked={rediscover} onChange={(e) => setRediscover(e.target.checked)} />
          화면 목록 새로 조사</label>}
      </UiRoles>
    </section>}
    {latest && !starting && <Report worker={control} options={options} key={latest.id} run={latest} korean={korean} working={working} onAct={act}
      onFresh={() => setFresh(true)} onOpen={onOpen} />}
  </div></PictureRoot.Provider>
}

/** Reused `[화면 개선]` pipeline embedded inside a oneshot run right after the Feature Board. */
export function OneshotUiPanel({ repo, run, busy, onRefresh, onReopenBoard, onAdopt }: {
  repo: string; run: Run; busy: boolean
  onRefresh: () => void
  onReopenBoard: (rid: string) => Promise<boolean>
  onAdopt: (cid: number) => Promise<boolean>
}) {
  const [fault, setFault] = useState('')
  const [working, setWorking] = useState(false)
  const [confirmBoard, setConfirmBoard] = useState(false)
  async function act(path: string, body?: unknown, method = 'POST'): Promise<boolean> {
    setWorking(true)
    try {
      await api.post(path, body, method, repo).then((r) => api.json(r, '화면 설계'))
      setFault('')
      return true
    } catch (err) { setFault(String(err instanceof Error ? err.message : err)); return false }
    finally { setWorking(false); onRefresh() }
  }
  const control: WorkerControl = { value: { fast: false, ...EMPTY }, picker: null }
  return <PictureRoot.Provider value={repo}>
    <div className="w-full space-y-4 px-10 py-6 max-[1500px]:px-7 max-[560px]:px-4">
      {fault && <p role="alert" className="whitespace-pre-wrap break-words rounded-md bg-destructive/10 px-3 py-2 text-destructive">{fault}</p>}
      <Report worker={control} key={run.id} run={run} korean working={busy || working} onAct={act}
        oneshot={{ reopenBoard: () => setConfirmBoard(true), adopt: onAdopt }} />
      {confirmBoard && run.phase === 'presets' && run.state === 'waiting' && !run.candidates?.items.length &&
        <Modal title="기능 보드를 다시 열까요?" onClose={() => setConfirmBoard(false)} locked={busy} foot={<>
          <Btn disabled={busy} onClick={() => setConfirmBoard(false)}>설계 계속하기</Btn>
          <Btn tone="danger" disabled={busy || working} onClick={() => void onReopenBoard(run.id)}>기능 보드 다시 열기</Btn>
        </>}>현재 설계 방향을 버리고 기능 보드로 돌아갑니다. 시안을 만들기 시작하면 돌아갈 수 없습니다.</Modal>}
    </div>
  </PictureRoot.Provider>
}

function modelLabel(model: string, effort?: string) {
  return effort ? `${model} (${effort})` : model
}

function modelMeta(run: Run) {
  if (run.state === 'running' && run.live?.model)
    return `${run.live.slot === 'fast' ? '보조' : '메인'} · ${modelLabel(run.live.model, run.live.effort)}`
  const main = run.roles?.main ?? run.role
  const fast = run.roles?.fast
  if (!main?.model) return ''
  const distinct = fast?.model && (fast.model !== main.model || (fast.effort || '') !== (main.effort || ''))
  return `메인 ${modelLabel(main.model, main.effort)}` + (distinct ? ` · 보조 ${modelLabel(fast.model, fast.effort)}` : '')
}

function Report({ worker, run, korean, working, onAct, onFresh, onOpen, oneshot, options = null }: {
  options?: api.Options | null
  worker: WorkerControl
  run: Run; korean: boolean; working: boolean
  onAct: (path: string, body?: unknown, method?: string) => Promise<boolean>; onFresh?: () => void
  onOpen?: (sid: string) => void
  oneshot?: OneshotUiBridge
}) {
  const [live, onLive] = useLive()
  const [editing, setEditing] = useState(false)
  const c = run.candidates
  const names = namesOf(c)
  const chosen = selectedScreens(run)
  const findings = chosen.flatMap((s) => s.findings)
  const items = c?.items ?? []
  // The overlay can be a paid translation. Send only the copy used by the current stage.
  const originals = [...(run.proposed?.routes ?? run.screens ?? []).map(r => r.name)]
  if (run.phase === 'preview' || run.phase === 'confirm') {
    originals.push(run.proposed?.note ?? '', ...(run.previews?.screens ?? []).flatMap(s =>
      [s.fault ?? '', ...(s.errors ?? []), ...(s.findings ?? []).map(f => f.name || f.what)]))
  }
  if (run.phase === 'depth' || (!c && run.phase === 'done')) {
    originals.push(...findings.flatMap(f => [f.what, f.fix ?? '', f.name ?? '', f.label ?? '']),
      ...(run.screens ?? []).flatMap(s => s.composition ? [s.composition.label, s.composition.why] : []))
  }
  if (run.phase === 'presets' && c) {
    originals.push(...Object.values(c.mark_reasons ?? {}), c.hold ?? '',
      ...(c.purposes ?? []).map(p => p.typed ? '' : p.purpose),
      ...(run.screens ?? []).flatMap(s => (s.composition?.actions ?? []).flatMap(a => [a.do, a.where ?? ''])),
      ...(c.concepts ?? []).flatMap(idea => [idea.label, idea.line, idea.pc, idea.phone,
        idea.interaction_archetype ?? '', idea.analogy_domain ?? '', idea.structural_transfer ?? '',
        ...(idea.references ?? []).map(r => r.take)]))
  }
  for (const i of items) {
    if (i.state === 'dropped') continue
    originals.push(i.concept?.name ?? '')
    if (i.id === c?.adopted?.id) {
      originals.push(i.summary ?? '', i.label ?? '', i.aim ?? '')
    }
    originals.push(...(i.variants?.items ?? []).map(v => v.label || v.summary))
  }
  const t = useOverlayLabels(originals, korean)
  const stage = stepOf(run)
  const focused = c?.items.find((i) => i.state !== 'dropped' && i.id === (c.adopted?.id ?? c.focus))
  const building = c?.items.find((i) => !['done', 'dropped'].includes(i.state))
  const finished = items.filter((i) => i.state === 'done').length
  const comparing = stage === 2 && (interactive(c) || !!focused)
  const round = (i: typeof focused) => `${(i?.rounds?.length ?? 1) - 1}회차`
  const notes = [
    oneshot ? '완료' : names.length ? (names.length > 1 ? `${t(names[0])} 외 ${names.length - 1}` : t(names[0])) : '고르기',
    c?.depth ? DEPTH_NAME[c.depth] ?? c.depth : c?.direct ? '자동 설계' : '설계 방향',
    focused ? `후보 ${letter(focused.id)}` : building ? `${letter(building.id)} 만드는 중` : finished ? `${finished}개 완료` : '2개 비교',
    oneshot ? '프런트 빌드' : run.task ?? '작업·PR']
  const open = run.state === 'running' || run.state === 'waiting'
  const live1 = live.rid === run.id && live.state !== 'off' && focused && live.cid === focused.id ? live : null
  const canChange = !oneshot && !run.oneshot && !c?.adopted && !live1 && run.state !== 'running'
  if (editing && !canChange) setEditing(false)
  const context = live1?.state === 'ready' ? '미사용 30분 후 자동 종료'
    : run.phase === 'build' && c?.depth ? DEPTH_NAME[c.depth] ?? c.depth : ''
  const cost = run.spent
  const meta = [modelMeta(run), context].filter(Boolean).join(' · ')
  const framed = live1?.state === 'ready' || live1?.state === 'starting'   // refused or failed: the pictures again
  // The adopted task, or its merge's revert, still on its way: the line spins while the card reads it again.
  const task = run.reverting ?? run.task ?? ''
  const moving = run.state === 'running' || live1?.state === 'starting' || (!!c?.adopted && MOVING.test(task))
  const resumable = run.state === 'stopped' && run.phase in PHASE && run.phase !== 'confirm' && run.phase !== 'done'
  const canRepick = !oneshot && !run.oneshot && run.state === 'stopped' && ['shoot', 'critique'].includes(run.phase)
    && !items.length && !!(run.proposed ?? run.profile)
  const fault = run.phase === 'confirm' && !!run.previews?.fault
  // A first build says what it answers: another composition than the one before, or the two it mixes.
  const first = building && !building.rounds?.length
  const studio = first && building?.studio
  const detail = studio && {
    keystone: studio.waiting ? '앞 후보 대표 화면 확정 대기' : '대표 화면 제작', polish: '초안 검사·필요한 부분 보정',
    fanout: `화면별 전개 (${studio.screens_done ?? 0}/${studio.screens_total ?? 1})`,
    gate: '일관성·품질 마무리', repair: '일관성·품질 자동 보정', done: '',
  }[studio.stage]
  const said = run.state === 'running' ? (building?.state === 'sync_system' ? '화면 간 스타일·셸 동기화 중'
    : building?.request?.scope === 'problems' ? `후보 ${letter(building.id)} · 문제 있는 화면만 보정 중`
    : building?.request?.batch_id ? `후보 ${letter(building.id)} · 예약 ${building.request.targets?.length}건 ${building.state === 'built' ? '화면 확인 중' : '일괄 수정 중'}`
    : first && building.preset === 'compose' ? '조합·일관성 정합 중'
    : building && run.phase === 'build' ? `후보 ${letter(building.id)} 만드는 중`
      + (detail ? ` · ${detail}` : first && building.mix ? ` (${building.mix.map(letter).join(' + ')} 섞기)`
        : first && building.id > 1 ? ` (${letter(building.id - 1)}와 다른 구성)` : '')
      : run.phase === 'identity' && c?.direct ? '두 시안의 방향 설계 중' : PHASE[run.phase] ?? run.phase)
    : run.state === 'waiting' ? (fault ? '멈춤 · 앱이 뜨지 않음' : `확인 대기 · ${PHASE[run.phase] ?? run.phase}`)
    : run.state === 'stopped' ? `멈춤 · ${PHASE[run.phase] ?? run.phase}`
    : live1?.state === 'starting' ? '실시간 화면 띄우는 중'
    : live1?.state === 'ready' ? live1.head ? `구현 결과 · ${live1.head.slice(0, 10)}` : `실행 중 · 후보 ${letter(focused!.id)} ${round(focused)}`
    : run.reverting ? (run.reverting === '머지됨' ? '되돌림 머지 완료' : `머지 되돌리는 중 · ${run.reverting}`)
    : c?.adopted ? (run.task === '머지됨' ? `머지 완료${run.pr ? ` · PR #${run.pr}` : ''}` : `작업 · ${run.task ?? ''}`)
    : comparing ? `시안 ${finished}개`
    : finished ? `완료 · 후보 ${finished}개` : '끝'
  const stopText = run.stopped && ((run.stopped.detail && run.stopped.detail !== run.stopped.reason ? run.stopped.detail
    : STOP_REASON[run.stopped.reason]) || run.stopped.detail || run.stopped.reason)
  const studioFirst = comparing && run.state === 'done' && !live1
  const controls = <>
    <RunBar moving={moving} tone={run.state === 'stopped' || fault ? 'stop' : task === '머지됨' ? 'ok' : 'plain'}
      state={said} since={run.state === 'running' ? run.live?.since ?? run.at?.[run.phase] : undefined} id={run.id.slice(0, 8)}
      meta={meta || undefined}>
      {!!cost?.calls && <Usage cost={cost} />}
      {canChange && <Btn tone="ghost" disabled={working} aria-expanded={editing}
        onClick={() => setEditing(!editing)}>모델 바꾸기</Btn>}
      {open && <Btn tone="ghost" disabled={working} onClick={() => void onAct(`/api/ui/runs/${run.id}/cancel`)}>멈추기</Btn>}
      {resumable && <Btn disabled={working} onClick={() => void onAct(`/api/ui/runs/${run.id}/resume`)}>재개</Btn>}
      {resumable && building?.state === 'revise' && building.request?.batch_id && <Btn disabled={working}
        onClick={() => void onAct(`/api/ui/runs/${run.id}/back`, { to: 'edits', batch_id: building.request?.batch_id })}>예약 다시 편집</Btn>}
      {canRepick && <Btn tone="ghost" disabled={working}
        onClick={() => void onAct(`/api/ui/runs/${run.id}/back`, { to: 'confirm' })}>← 화면·설정으로 돌아가기</Btn>}
      {live1 && <Btn tone="ghost" onClick={() => onLive('/api/ui/live/stop')}>실시간 끄기</Btn>}
      {onFresh && !open && !live1 && <Btn tone="ghost" disabled={working} onClick={onFresh}>새 진단</Btn>}
    </RunBar>
    {canChange && editing && <UiRoles key={JSON.stringify([run.id, run.roles ?? run.role])}
      run={run} options={options} busy={working} submit="바꾸기" onCancel={() => setEditing(false)}
      onSave={async roles => {
        const saved = await onAct(`/api/ui/runs/${run.id}/models`, roles)
        if (saved) setEditing(false)
        return saved
      }} />}
  </>
  return <section aria-label={oneshot ? '원샷 프런트엔드 설계' : '화면 개선'} className="@container space-y-4">
    {!comparing && <><Title text={titleOf(run, focused, framed)}
      line={run.phase === 'confirm' && !fault ? '비교할 화면을 고르세요. 창을 펼치면 같은 화면의 다른 상태도 선택할 수 있습니다.' : undefined} />
    <StepBar at={stage} notes={notes} steps={oneshot ? ['기능 보드', '설계 방향', '시안 비교·수정', '프런트엔드 제작'] : undefined} /></>}
    {!studioFirst && controls}
    {run.state === 'stopped' && stopText && <Stopped text={stopText} />}
    {stage === 0 && run.phase !== 'done' && <ScreensStage run={run} t={t} working={working} onAct={onAct} />}
    {stage > 0 && c && (chosen.length > 0 || run.phase === 'identity') && <Stages worker={worker} run={run} screens={chosen} working={working} onAct={onAct} t={t}
      live={live} onLive={onLive} onOpen={onOpen} report={<Reported screens={chosen} t={t} />} oneshot={oneshot} korean={korean} />}
    {studioFirst && controls}
    {run.state === 'done' && !c && chosen.length > 0 && <details className={card}>
      <summary className="cursor-pointer text-muted-foreground">진단 보고서 · {tierCounts(chosen.flatMap((s) => s.findings))}</summary>
      <Reported screens={chosen} t={t} /></details>}
  </section>
}

/** Why the run stopped: its first line, the command's own output folded under it. */
function Stopped({ text }: { text: string }) {
  return <div role="alert" className="not-prose min-w-0 rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-[12.5px] text-destructive">
    <ProblemNote problems={[text]} />
  </div>
}

/** The stage's heading: what the person is looking at, or waiting on, now. */
function titleOf(run: Run, focused: Item | undefined, live: boolean): string {
  const c = run.candidates
  if (c?.adopted && run.reverting) return run.reverting === '머지됨' ? '되돌림이 머지됐습니다' : '머지를 되돌리는 중'
  if (c?.adopted && focused) return run.task === '머지됨' ? `후보 ${letter(focused.id)}가 머지됐습니다`
    : `후보 ${letter(focused.id)}를 작업으로 넘겼습니다`
  if (live) return '실시간 화면에서 변형 고르기'
  if (['shoot', 'critique'].includes(run.phase)) return '고른 화면 진단 중'
  if (run.phase === 'depth') return '얼마나 바꿀까요?'
  if (run.phase === 'identity') return '후보 방향 찾는 중'
  if (run.phase === 'presets') return '이 방향으로 후보 만들기'
  if (c?.items.length) return `후보 ${c.items.filter((i) => i.state !== 'dropped').length}개 비교`
  return run.phase === 'done' ? '화면 진단' : '고칠 화면 고르기'
}

/** Stage 1: the screens found, shot as they are, picked; then the picked ones shot at every width and judged. */
function ScreensStage({ run, t, working, onAct }: {
  run: Run; t: (s: string) => string; working: boolean; onAct: (path: string, body?: unknown, method?: string) => Promise<boolean>
}) {
  if ((run.phase === 'confirm' || run.phase === 'preview') && run.proposed) return <Pick key={JSON.stringify(run.proposed)} run={run}
    proposed={run.proposed} previews={run.previews} t={t} working={working || run.state !== 'waiting'}
    onConfirm={(p) => void onAct(`/api/ui/runs/${run.id}/profile`, p, 'PUT')}
    onShoot={(p) => void onAct(`/api/ui/runs/${run.id}/preview`, p)} />
  if (['shoot', 'critique'].includes(run.phase)) {
    const names = namesOf(run.candidates)
    const shooting = run.phase === 'shoot'
    const rows: Step[] = [
      { label: '선택한 화면의 크기별 촬영과 자동 검사', state: shooting ? 'now' : 'done',
        time: shooting ? undefined : took(run.at, 'shoot', 'critique') },
      { label: '비평 · 구성 판정과 할 수 있는 일 찾기', state: shooting ? 'wait' : 'now' },
      { label: run.candidates?.direct ? '두 시안의 방향 설계' : '깊이 고르기', state: 'wait' }]
    const shown = names.map((n) => run.previews?.screens.find((s) => s.name === n))
    const group: Shot[] = names.map((n, i) => {
      const shots = { ...(shown[i]?.pictures ?? { [String(PC)]: shown[i]?.picture }) }
      for (const [w, part] of Object.entries(run.diagnosis?.[n] ?? {})) {
        if (part.picture && (w === String(PC) || w === '375')) shots[w] = part.picture
      }
      return { title: t(n), shots }
    })
    return <div className="grid items-start gap-4 @3xl:grid-cols-[minmax(16rem,1fr)_2fr]">
      <div className={card}><div className={heading}>진단 진행</div><div className="mt-2"><Progress rows={rows} /></div></div>
      <div className={card}><div className={heading}>진단 대상 ({names.length}개)</div>
        <div className="mt-2 grid gap-3 @sm:grid-cols-2 @5xl:grid-cols-3">{names.map((n, i) => {
          const size = (run.profile ?? run.proposed)?.routes.find((r) => r.name === n)?.size
          const parts = Object.entries(run.diagnosis?.[n] ?? {})
          const total = size ? 1 : 8
          const done = parts.filter(([, p]) => p.done).length
          const fault = parts.find(([, p]) => p.fault)
          const active = parts.find(([, p]) => !p.done && !p.fault)
          const status = done === total || !shooting ? '촬영 및 검사 완료'
            : active && run.state === 'running' ? `${size?.[0] ?? active[0]}px · ${active[1].picture ? '자동 검사 중' : '촬영 중'}`
            : parts.length ? '진단 중단' : '본 진단 대기'
          return <div key={n} className="min-w-0 space-y-1">
            <div className="truncate text-muted-foreground">{t(n)}</div>
            <ShotButton group={group} index={i} width={PC} size={size}>
              {shown[i]?.fault ? '미리보기 실패' : '촬영 대기'}
            </ShotButton>
            {fault ? <ProblemNote className="text-destructive"
              problems={[`${size?.[0] ?? fault[0]}px · ${fault[1].picture ? '자동 검사 실패' : '촬영 실패'} — ${fault[1].fault}`]} />
              : !parts.length && shown[i]?.fault ? <ProblemNote className="text-destructive" problems={[shown[i].fault]} />
              : <p className="text-faint">{status}{shooting && parts.length > 0 && ` · ${done}/${total}`}</p>}
          </div>
        })}</div></div>
    </div>
  }
  // Finding the screens: the commit, the model's proposal, then each proposed screen shot as it is.
  return <div className={card}><Progress rows={[
    { label: '기준 커밋', state: run.phase === 'base' ? 'now' : 'done',
      time: run.phase === 'base' ? undefined : took(run.at, 'base', 'profile') },
    { label: '실행 명령과 화면 목록 제안', state: run.phase === 'profile' ? 'now' : run.phase === 'base' ? 'wait' : 'done',
      time: run.phase === 'preview' ? took(run.at, 'profile', 'preview') : undefined },
    { label: '화면마다 PC·휴대폰 찍기와 자동 검사', state: run.phase === 'preview' ? 'now' : 'wait' }]} />
    {run.live?.last && <p className="mt-2 truncate font-mono text-[11px] text-faint">{run.live.last}</p>}</div>
}

/** The proposal as the person leaves it: the screens to improve picked on their pictures, and the command and the
 * screen list correctable under a fold, shot again on request. */
function Pick({ run, proposed, previews, t, working, onConfirm, onShoot }: {
  run: Run; proposed: Profile; previews?: Previews; t: (s: string) => string; working: boolean
  onConfirm: (p: Profile & { screens: string[]; direct?: boolean }) => void; onShoot: (p: Profile) => void
}) {
  const [command, setCommand] = useState(proposed.command)
  const [manual, setManual] = useState(false)
  const [backend, setBackend] = useState(proposed.backend?.command ?? '')
  const [backendReady, setBackendReady] = useState(proposed.backend?.ready ?? '/')
  const [setup, setSetup] = useState(proposed.setup ?? '')
  // A ready script travels by its tag on the line, `준비 N`: a rename keeps it, a deleted line drops it, and the
  // person may move it; nothing is matched by name or path.
  const scripts = [...new Set(proposed.routes.flatMap((r) => r.ready ? [r.ready] : []))]
  const [scriptEdits, setScriptEdits] = useState(scripts)
  const fixtures = proposed.routes.flatMap((r) => r.mocks ? [r.mocks] : [])
  const tagged = (r: Route) => (r.ready ? ` | 준비 ${scripts.indexOf(r.ready) + 1}` : '')
    + (r.surface ? ` | ${r.surface}` : '')
    + (r.state_of ? ` | 기준 ${r.state_of}` : '')
    + (r.mocks ? ` | 픽스처 ${fixtures.indexOf(r.mocks) + 1}` : '')
    + (r.size ? ` | ${r.size[0]}x${r.size[1]}` : '')
  const [routes, setRoutes] = useState(proposed.routes.map((r) => `${r.name} | ${r.path}${tagged(r)}`).join('\n'))
  const parsed: (Route & { tag?: string })[] = routes.split('\n').map((l) => l.trim()).filter(Boolean).map((l) => {
    const [name = '', path = '', ...tags] = l.split('|').map((p) => p.trim())
    let mocks: Mocks | undefined
    let surface: Route['surface'], state_of: string | undefined
    let ready: string | undefined, size: [number, number] | undefined, tag = ''
    for (const x of tags.filter(Boolean)) {
      const n = /^준비 (\d+)$/.exec(x)?.[1], s = /^(\d+)x(\d+)$/.exec(x)
      const f = /^픽스처 (\d+)$/.exec(x)?.[1]
      if (f && fixtures[Number(f) - 1]) mocks = fixtures[Number(f) - 1]
      else if (n && scripts[Number(n) - 1]) ready = scriptEdits[Number(n) - 1].trim()
      else if (s) size = [Number(s[1]), Number(s[2])]
      else if (x === 'app' || x === 'standalone' || x === 'passive') surface = x
      else if (x.startsWith('기준 ')) state_of = x.slice(3).trim()
      else tag = x
    }
    return { name, path, surface, state_of, ...(mocks ? { mocks } : {}), ...(ready ? { ready } : {}), ...(size ? { size } : {}), ...(tag ? { tag } : {}) }
  })
  const [width, setWidth] = useState(PC)
  const [fixing, setFixing] = useState(!!previews?.fault)
  const [picked, setPicked] = useState<string[]>(proposed.routes[0] ? [proposed.routes[0].name] : [])
  const toggle = (name: string) => setPicked((p) => p.includes(name) ? p.filter((n) => n !== name) : [...p, name])
  // Only names still on a line go: a renamed or deleted line drops its pick.
  const screens = picked.filter((n) => parsed.some((r) => r.name === n))
  const formed = !!command.trim() && parsed.length > 0 && parsed.every((r) => r.name && r.path.startsWith('/') && !r.tag)
  const profile = { mocks: proposed.mocks,
    backend: backend.trim() ? { command: backend.trim(), ready: backendReady.trim() || '/' } : undefined,
    command: command.trim(), seed: proposed.seed ?? '', routes: parsed, note: proposed.note,
    ...(setup.trim() ? { setup: setup.trim() } : {}) }
  const shown = (name: string) => previews?.screens.find((s) => s.name === name)
  const changed = profile.backend?.command !== proposed.backend?.command ||
    (profile.backend?.ready ?? '/') !== (proposed.backend?.ready ?? '/') ||
    profile.command !== proposed.command || setup.trim() !== (proposed.setup ?? '') ||
    parsed.length !== proposed.routes.length ||
    parsed.some((r, i) => {
      const old = proposed.routes[i]
      return r.mocks !== old.mocks || r.name !== old.name || r.path !== old.path ||
        r.ready !== old.ready || r.surface !== old.surface || r.state_of !== old.state_of || String(r.size) !== String(old.size)
    })
  const blocked = screens.some((n) => {
    const card = shown(n)
    const widths = proposed.routes.find((r) => r.name === n)?.size ? [PC] : [PC, 375]
    return card?.fault || widths.some((w) => !card?.parts?.[w]?.done || !card.pictures?.[w])
  })
  const preview = run.phase === 'preview'
  const stopped = run.state === 'stopped'
  const incomplete = previews?.screens.some((s) => s.fault)
  // The screens the detector found most on first: the likeliest to need the work.
  const listed = parsed.filter((r) => r.name)
    .sort((a, b) => preview ? 0 : (shown(b.name)?.findings?.length ?? -1) - (shown(a.name)?.findings?.length ?? -1))
  const checked = previews?.screens.some((s) => s.findings)
  const group: Shot[] = listed.map((r) => {
    const p = shown(r.name)
    return { title: t(r.name), sub: r.path, shots: p?.pictures ?? { [String(PC)]: p?.picture } }
  })
  return <>
    {run.reused_profile && <p className="text-faint">같은 커밋에서 확인한 실행 명령과 화면 목록을 사용했습니다.</p>}
    {previews?.fault && <div role="alert" className="not-prose flex min-w-0 flex-wrap items-start gap-3 rounded-lg border border-destructive/40 bg-destructive/10 p-4 text-[12.5px]">
      <div className="min-w-0 flex-1"><ProblemNote problems={[previews.fault]} className="text-destructive" />
        <p className="mt-1 text-muted-foreground">실행 명령이나 앱 초기화 스크립트를 확인하고 다시 찍어 주세요.</p>
      </div>
      {!fixing && <Btn tone="primary" onClick={() => { setFixing(true); window.setTimeout(() => document.getElementById(`${run.id}-command`)?.focus()) }}>
        실행 설정 고치기</Btn>}
    </div>}
    <div className="flex flex-wrap items-center gap-3"><RatioSeg width={width} setWidth={setWidth} />
      {preview ? <span role="status" className="text-faint">{stopped ? '멈춤' : run.live?.phase?.startsWith('preview:repair') ? '실행 설정 보정 중' : '촬영 및 자동 검사 중'} · 미리 선택할 수 있습니다</span>
        : checked && <span className="text-faint">자동 검사 발견 많은 순</span>}
      {!preview && incomplete && !changed && <Btn disabled={working} onClick={() => onShoot(proposed)}>실패한 화면 크기만 다시 검사</Btn>}</div>
    <div role="group" aria-label="고칠 화면" className="grid items-start gap-4 @2xl:grid-cols-2 @5xl:grid-cols-3">
      {listed.map((r, i) => {
        if (rootOf(r, listed) !== r) return null
        const states = listed.filter(s => s !== r && rootOf(s, listed) === r)
        const selected = states.filter(s => screens.includes(s.name)).length
        const failures = states.filter(s => shown(s.name)?.fault).length
        const p = shown(r.name)
        const on = screens.includes(r.name)
        const target = r.size ? PC : width
        const widths = r.size ? [PC] : [PC, 375]
        const pending = (preview || p?.parts) && widths.some((w) => !p?.parts?.[w]?.done && !p?.parts?.[w]?.fault)
        const current = run.live?.phase === 'preview ' + r.name
        const waiting = stopped ? '멈춤' : current ? '촬영 중' : '촬영 차례 대기'
        return <div key={r.name} className={cn(card, 'flex min-w-0 flex-col gap-2 p-3', on && 'border-primary ring-1 ring-primary')}>
          {p?.parts && !p.pictures?.[target]
            ? <div className="flex h-40 items-center justify-center rounded-md bg-secondary text-faint">
              {p.parts[target]?.fault ? '촬영 실패' : waiting}</div>
            : <ShotButton group={group} index={i} width={target} size={r.size}>
              {p?.fault && !p.parts ? <ProblemNote problems={[`찍지 못했다 — ${t(p.fault)}`]} className="text-left text-destructive" />
                : preview ? waiting : '찍은 그림이 없다'}
            </ShotButton>}
          <label className="flex min-w-0 cursor-pointer items-center gap-2">
            <input type="checkbox" checked={on} disabled={working && !preview} onChange={() => toggle(r.name)} className="size-4 accent-primary" />
            <span className="truncate font-heading text-[14px] font-semibold" title={r.name}>{t(r.name)}</span>
            {(r.mocks?.length || proposed.mocks?.length) ? <span className="shrink-0 rounded bg-secondary px-1.5 text-xs">픽스처</span> : null}
            <span className="ml-auto shrink-0 font-mono text-[11px] text-faint">{r.size ? `${r.size[0]}×${r.size[1]}` : r.path}</span>
          </label>
          {widths.map((w) => {
            const part = p?.parts?.[w]
            return part?.fault && <ProblemNote key={w} className="text-destructive"
              problems={[`${r.size?.[0] ?? w}px · ${part.picture ? '자동 검사 미완료' : '촬영 실패'} — ${t(part.fault)}`]} />
          })}
          {pending && !stopped && current && <span className="flex items-center gap-2 text-faint"><Spinner />촬영 및 검사 중</span>}
          {p?.findings && (p.findings.length > 0 || (!pending && !p.fault && !previews?.fault && widths.every((w) => p.parts?.[w]?.done && p.pictures?.[w]))) ? <Checked found={p.findings} t={t} />
            : !!p?.errors?.length && <p className="break-words text-[12px] text-wait">{p.errors.map(t).join(' · ')}</p>}
          {states.length > 0 && <details className="border-t border-border pt-2 text-[13px]">
            <summary className="cursor-pointer py-1 text-muted-foreground">
              세부 상태 {states.length}개 · {selected}개 선택
              {failures > 0 && <span className="ml-2 text-wait">{failures}개 촬영 실패</span>}
            </summary>
            {states.length > 1 && <Btn tone="ghost" disabled={working && !preview} onClick={() => {
              const names = states.map(s => s.name)
              setPicked(p => selected === names.length ? p.filter(n => !names.includes(n)) : [...new Set([...p, ...names])])
            }}>{selected === states.length ? '세부 상태 전체 해제' : '세부 상태 전체 선택'}</Btn>}
            {states.map(s => {
              const shot = shown(s.name)
              const size = s.size ? PC : width
              return <div key={s.name} className="flex flex-wrap items-center gap-2 py-1">
                <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2 py-1">
                  <input type="checkbox" checked={screens.includes(s.name)} disabled={working && !preview}
                    onChange={() => toggle(s.name)} className="size-4 accent-primary" />{t(s.name)}
                </label>
                {shot?.pictures?.[size] && <ShotButton link="캡처 보기" group={group} index={listed.indexOf(s)} width={size} size={s.size} />}
                {shot?.fault ? <ProblemNote problems={[t(shot.fault)]} className="w-full text-destructive" />
                  : shot?.findings?.length ? <Checked found={shot.findings} t={t} /> : null}
              </div>
            })}
          </details>}
        </div>
      })}
    </div>
    {!preview && !previews?.fault && <div className={cn(card, 'flex flex-wrap items-center gap-3')}>
      <span className="min-w-0 flex-1 text-muted-foreground">{screens.length
        ? `${screens.length}개 선택 · ${manual ? '진단 결과를 보고 방향과 기능을 고릅니다.' : '대표 화면부터 두 시안으로 만듭니다.'}`
        : '고칠 화면을 하나 이상 고르세요.'}</span>
      {changed ? <span className="text-wait">수정한 설정으로 다시 찍어 주세요.</span>
        : blocked && <span className="text-wait">미완료 화면을 다시 검사하거나 선택에서 빼 주세요.</span>}
      <label className="flex items-center gap-2"><input type="checkbox" checked={manual} disabled={working}
        onChange={e => setManual(e.target.checked)} />설계 방향 직접 고르기</label>
      <Btn tone="primary" disabled={working || !formed || !screens.length || changed || blocked}
        onClick={() => onConfirm({ ...profile, screens, direct: !manual })}>{manual ? '진단부터 보기' : '바로 시안 만들기'} →</Btn>
    </div>}
    {!preview && <details open={fixing} onToggle={(e) => setFixing(e.currentTarget.open)} className={card}>
      <summary className="cursor-pointer text-muted-foreground">실행 명령과 앱 초기화, 화면 목록 고치기</summary>
      <label className="mt-3 block">실행 명령 <span className="text-faint">· PowerShell, 포트는 <code>$env:PORT</code></span>
        <input id={`${run.id}-command`} value={command} onChange={(e) => setCommand(e.target.value)} disabled={working}
          className="mt-1 w-full rounded-md border border-input bg-background p-2 font-mono text-[12.5px]" /></label>
      <label className="mt-3 block">백엔드 명령 <span className="text-faint">· 선택 사항, 포트는 <code>$env:API_PORT</code></span>
        <input value={backend} onChange={(e) => setBackend(e.target.value)} disabled={working}
          className="mt-1 w-full rounded-md border border-input bg-background p-2 font-mono text-[12.5px]" /></label>
      {backend.trim() && <label className="mt-3 block">백엔드 준비 확인 경로 <span className="text-faint">· 비우면 /을 사용합니다</span>
        <input value={backendReady} onChange={(e) => setBackendReady(e.target.value)} disabled={working} placeholder="/"
          className="mt-1 w-full rounded-md border border-input bg-background p-2 font-mono text-[12.5px]" /></label>}
      <label className="mt-3 block">화면 <span className="text-faint">· 한 줄에 하나, <code>이름 | 경로</code>, 준비 단계가 있으면
        <code>| 준비 N</code>, 픽스처가 있으면 <code>| 픽스처 N</code>.
        공통 메뉴는 app, 독립 화면은 standalone, 표시 전용은 passive. 같은 화면의 다른 상태에는 <code>| 기준 화면명</code>을 붙입니다.</span>
        <textarea value={routes} onChange={(e) => setRoutes(e.target.value)} disabled={working} rows={Math.max(3, parsed.length + 1)}
          className="mt-1 w-full resize-y rounded-md border border-input bg-background p-2 font-mono text-[12.5px]" /></label>
      {parsed.filter((r) => r.tag).map((r) => <p key={r.name} role="alert" className="mt-2 text-destructive">
        {r.name} — <code>{r.tag}</code> 는 알 수 없는 화면 설정입니다</p>)}
      <label className="mt-3 block">앱 초기화 <span className="text-faint">· 앱 시작 시 한 번 실행할 JavaScript입니다. 비우면 건너뜁니다.</span>
        <textarea value={setup} onChange={(e) => setSetup(e.target.value)} disabled={working} rows={setup ? 6 : 2}
          spellCheck={false} className="mt-1 w-full resize-y rounded-md border border-input bg-background p-2 font-mono text-[12.5px]" /></label>
      {scriptEdits.map((s, i) => <label key={i} className="mt-3 block">
        준비 {i + 1} <span className="text-faint">· 촬영 전에 실행할 JavaScript입니다. 비우면 건너뜁니다.
          {s.trim() && !parsed.some((r) => r.ready === s.trim()) && ' (지금은 어느 화면에도 붙어 있지 않다)'}</span>
        <textarea value={s} disabled={working} rows={5} spellCheck={false}
          onChange={(e) => setScriptEdits(scriptEdits.map((value, j) => j === i ? e.target.value : value))}
          className="mt-1 w-full resize-y rounded-md border border-input bg-background p-2 font-mono text-[12.5px]" />
      </label>)}
      <p className="mt-2 text-faint">{proposed.seed
        ? <>앱이 뜰 때마다 <code>{proposed.seed}</code> 로 데이터를 채운다</> : '별도 데이터 파일 없이 앱을 실행한다'}</p>
      {proposed.note && <p className="mt-2 text-wait">{t(proposed.note)}</p>}
      <Btn tone={previews?.fault ? 'primary' : 'plain'} className="mt-3" disabled={working || !formed}
        onClick={() => onShoot(profile)}>이 설정으로 다시 찍기</Btn>
    </details>}
  </>
}

const chip = 'rounded px-1.5 text-[11.5px]'

/** What the detector found on a screen before the pick: how many, a sideways overflow on the phone, and the first. */
function Checked({ found, t }: { found: Finding[]; t: (s: string) => string }) {
  if (!found.length) return <div><span className={cn(chip, 'bg-secondary text-muted-foreground')}>정적 규칙 위반 없음</span></div>
  const floor = found.some((f) => f.tier === 'floor')
  const sparse = found.some((f) => f.rule === 'blank-canvas' || f.rule === 'sparse-content')
  const wide = found.some((f) => (f.rule === 'horizontal-overflow' || f.what.startsWith('가로로 넘친다')) && f.widths.some((w) => w < 800))
  return <div className="min-w-0 space-y-1">
    <div className="flex flex-wrap gap-1.5">
      <span className={cn(chip, floor ? 'bg-destructive/15 text-destructive' : 'bg-wait/15 text-wait')}>{sparse ? '화면 구성 부족' : '자동 검사'} {found.length}</span>
      {wide && <span className={cn(chip, 'bg-secondary text-muted-foreground')}>휴대폰 넘침</span>}</div>
    <p className="truncate text-[12px] text-muted-foreground" title={found.map((f) => t(f.name || f.what)).join('\n')}>
      {t(found[0].name || found[0].what)}</p>
  </div>
}

/** The diagnosis folded: each picked screen's pictures and findings by tier. */
function Reported({ screens, t }: { screens: Screen[]; t: (s: string) => string }) {
  return <div className="mt-2 space-y-4">{screens.map((s) => <ScreenReport key={s.name} screen={s} t={t} />)}</div>
}


function ScreenReport({ screen, t }: { screen: Screen; t: (s: string) => string }) {
  const [width, setWidth] = useState(PC)
  const counts = (Object.keys(TIER) as Tier[]).map((tier) => [tier, screen.findings.filter((f) => f.tier === tier)] as const)
  return <section aria-label={`화면 ${screen.name}`}>
    <div className="flex flex-wrap items-baseline gap-2">
      <h3 className="font-heading text-[14px] font-semibold">{t(screen.name)}</h3>
      <span className="font-mono text-faint">{screen.path}</span>
      <span className="ml-auto text-faint">{tierCounts(screen.findings)}</span>
    </div>
    {!screen.size && <RatioTabs width={width} setWidth={setWidth} broken={brokenAt(screen.findings, screen.shots)} />}
    <div role="tabpanel">{screen.shots[String(width)] &&
      <Picture src={screen.shots[String(width)]} alt={`${screen.name} · ${width}px`} />}</div>
    {counts.filter(([, list]) => list.length).map(([tier, list]) => <div key={tier} className="mt-3">
      <div className="font-heading text-[12px] font-semibold">{TIER[tier].label}
        <span className="font-normal text-faint"> · {TIER[tier].note}</span></div>
      <ul className="mt-1 space-y-1.5">{list.map((f, i) => <li key={i} className="break-words">
        <span className="text-faint">{SOURCE[f.source]}{f.name && ` · ${t(f.name)}`} · {f.widths.join(', ')}px</span>
        <Said line={t(f.label ?? '')} more={[t(f.what) + (f.where ? ` — ${f.where}` : ''),
          f.fix ? `고칠 방향: ${t(f.fix)}` : '']} />
      </li>)}</ul>
    </div>)}
  </section>
}
