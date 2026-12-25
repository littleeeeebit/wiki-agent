import { OneshotChapters } from './OneshotChapters'
import { Btn } from './Modal'
import { type Inspection } from '@/lib/oneshot'
import { type ReactNode, useEffect, useState } from 'react'
import { api, type AiEvaluation, type EvalTrack, type MeasureRun, type MeasureView, type Metric, type SpecView } from '@/lib/oneshot'
import { formatHolders, formatSeconds, PHASE_LABELS, REASON_LABELS } from '@/lib/resourceLabels'
import { cn } from '@/lib/utils'

const status = {
  approved: '승인됨', needs_owner: '주인 확인 필요', running: '진행 중', failed: '실패', queued: '대기',
  ready: '실측 대기', active: '실측 대기', stale: '재실측 필요', stopped: '멈춤',
}
const tiers = { free_deterministic: '무료', free_local: '로컬', paid_external: '유료·외부', owner: '사람 필요' }
const sound: Record<string, string> = {
  naturalness: '자연스러움', speaker_match: '화자 일치', emotion: '감정', timing: '타이밍', completeness: '누락 여부', clean: '음질',
}
const badge = 'rounded bg-secondary px-1.5 py-0.5 text-xs font-medium'
const column = 'min-w-0 space-y-2 p-4 break-keep'
const dollars = (value: number) => value > 0 && value < 0.01 ? '$0.01 미만' : `$${value.toFixed(2)}`
const tier = (m: Metric) => m.cost_tier ?? (m.person ? 'owner' : m.calls?.length ? 'paid_external' : 'free_deterministic')
const value = (v: number | boolean | null, unit: string) =>
  v == null ? '값 없음' : typeof v === 'boolean' ? v ? '예' : '아니오' : `${v}${unit}`

function Checks({ measure }: { measure: MeasureView }) {
  const contract = measure.contract_summary
  return <section className={column}>
    <h3 className="text-[15px] font-semibold">① 재귀·사전 테스트</h3>
    <p className="text-muted-foreground">무료 또는 저비용</p>
    {measure.smoke_status?.map(s => <div key={s.id} className="space-y-1">
      <div className="flex flex-wrap items-center justify-between gap-1">
        <code>{s.id}</code>
        <span className={cn(badge, s.cached && s.verified !== false && 'text-st-ready')}>
          {!s.cached ? '실행 필요' : s.verified === false ? '이전 캐시 있음' : '캐시 재사용'}
        </span>
      </div>
      <p className="text-muted-foreground">경로 규칙 {s.owns}개 · 무응답 {s.minutes}분 후 중단</p>
      {s.log_tail && <details><summary className="cursor-pointer">마지막 출력</summary>
        <pre className="mt-1 whitespace-pre-wrap text-xs">{s.log_tail}</pre></details>}
    </div>)}
    {contract && <div className="space-y-1 border-t border-border pt-2">
      <p>고정 계약 테스트 {contract.cases}개 · 파일 {contract.files}개</p>
      {Object.entries(contract.after_measure).map(([id, cases]) => <details key={id}>
        <summary className="cursor-pointer">{id} 실측 후 검사 {cases.length}개</summary>
        {cases.map((name, i) => <code key={i} className="block">{name}</code>)}
      </details>)}
    </div>}
  </section>
}

function Findings({ run, id }: { run: MeasureRun; id?: string }) {
  const episode = run.episodes?.find(e => e.id === id)
  const nested = id ? undefined : run.episodes
  const ear = episode?.ear ?? (id && run.ear?.episode && run.ear.episode !== id ? undefined : run.ear)
  const eye = episode?.eye ?? (id && run.eye?.episode && run.eye.episode !== id ? undefined : run.eye)
  return <>
    {(run.ai_skipped || episode?.ai_skipped) && <p className="text-muted-foreground">눈·귀 AI 평가 생략</p>}
    {(episode?.error || run.error && (!id || !run.episode || id === run.episode)) &&
      <p className="text-destructive">{episode?.error || run.error}</p>}
    {nested?.map(e => <Media key={e.id} ear={e.ear} eye={e.eye} />)}
    <Media ear={nested?.some(e => e.ear) ? undefined : ear} eye={nested?.some(e => e.eye) ? undefined : eye} />
  </>
}

function Media({ ear, eye }: Pick<MeasureRun, 'ear' | 'eye'>) {
  return <>
    {ear?.confirmed_windows != null && <p>소리 {ear.windows}구간 중 {ear.confirmed_windows}구간을 Hydrogen이 확인하고 채점했습니다.</p>}
    {eye?.confirmed_windows != null && <p>시각 자료 {eye.windows}건 중 {eye.confirmed_windows}건을 Hydrogen이 확인하고 채점했습니다.</p>}
    {!!ear?.major?.length && <div className="space-y-2">
      <h4 className="font-semibold text-destructive">소리 평가 큰 문제 {ear.majors}개</h4>
      {ear.major.map((f, i) => <div key={i}>
        <p className="font-medium">{f.start}–{f.end}초 · {sound[f.kind] ?? f.kind}</p>
        <p>원본 “{f.original}”</p><p>출력 “{f.output}”</p>
        {(f.heard || f.why) && <p className="text-muted-foreground">{f.heard || f.why}</p>}
      </div>)}
    </div>}
    {ear?.scores && Object.keys(ear.scores).length > 0 && <p className="text-muted-foreground">{Object.entries(ear.scores).map(([k, v]) =>
      `${sound[k] ?? k} ${v}점`).join(' · ')}</p>}
    {!!eye?.major?.length && <div className="space-y-2">
      <h4 className="font-semibold text-destructive">시각 평가 큰 문제 {eye.majors}개</h4>
      {eye.major.map((f, i) => <div key={i}>
        <p className="font-medium">{f.start}–{f.end}초 · {f.watched}</p>
        <p>관찰한 내용 · {f.seen}</p><p>기대했던 결과 · {f.expected}</p>
      </div>)}
    </div>}
  </>
}

function Results({ measure, track }: { measure: MeasureView; track?: EvalTrack }) {
  const episode = measure.plan?.episodes.find(e => e.id === track?.id)
  const all = measure.plan?.metrics ?? measure.runs.at(-1)?.metrics ?? []
  const metrics = all.filter(m => !episode || episode.metrics.includes(m.id))
  const runs = measure.runs.filter(r => !episode || r.episodes?.some(e => e.id === episode.id) ||
    (!r.episodes?.length && measure.plan?.episodes.length === 1 && track?.status !== 'queued'))
  const run = runs.at(-1)
  const previous = runs.at(-2)
  const rule = episode?.evaluation
  return <section className={column}>
    <h3 className="text-[15px] font-semibold">② 실측 기준 {run && <span className="font-mono text-muted-foreground">m{run.n}</span>}</h3>
    {track && <p>{track.what}</p>}
    {rule?.criteria.map((c, i) => <p key={i}>{c}</p>)}
    {rule?.min_score && <p>항목별 {rule.min_score}점 이상</p>}
    {Object.entries(tiers).map(([key, label]) => {
      const group = metrics.filter(m => tier(m) === key)
      if (!group.length) return null
      return <div key={key} className="space-y-2 border-t border-border pt-2">
        <span className={badge}>{label}</span>
        {group.map(m => {
          const now = run?.metrics?.find(x => x.id === m.id)
          const before = previous?.metrics?.find(x => x.id === m.id)
          const pending = !now || (run?.mode === 'auto' && m.person)
          const delta = !pending && typeof now.value === 'number' && typeof before?.value === 'number'
            && before.unit === now.unit && !(previous?.mode === 'auto' && before.person)
            ? Number((now.value - before.value).toPrecision(6)) : null
          return <div key={m.id}>
            <p>{m.what} <span className="text-muted-foreground">{m.pass.op} {value(m.pass.value, m.unit)}</span></p>
            {pending ? <p className="text-muted-foreground">측정 대기</p> : <p className="tabular-nums">
              <span className={now.ok ? 'text-st-ready' : 'text-destructive'}>
                {now.ok ? '통과' : '실패'} · {value(now.value, now.unit)}
              </span>
              {delta != null && <span className="text-muted-foreground"> · m{previous?.n} 대비 {delta > 0 ? '+' : ''}{delta}{now.unit}</span>}
            </p>}
          </div>
        })}
      </div>
    })}
    {run && <Findings run={run} id={track?.id} />}
    {previous && <details>
      <summary className="cursor-pointer">지난 회차와 비교 ({runs.length - 1}회)</summary>
      {runs.slice(0, -1).reverse().map(r => <div key={r.n} className="mt-2 border-t border-border pt-2">
        <p className="font-mono">m{r.n} · {r.head.slice(0, 8)}</p>
        {r.metrics?.filter(x => metrics.some(m => m.id === x.id) && !(x.person && r.mode === 'auto')).map(x =>
          <p key={x.id}>{x.what} · {value(x.value, x.unit)} · {x.ok ? '통과' : '실패'}</p>)}
        <Findings run={r} id={track?.id} />
      </div>)}
    </details>}
    {!!measure.cut_measures?.length && <details>
      <summary className="cursor-pointer">중단된 실측 ({measure.cut_measures.length}회)</summary>
      {measure.cut_measures.map((c, i) => <p key={i} className="mt-1">
        m{c.n} · {c.head?.slice(0, 8)} · {c.episode} {c.mode === 'owner' ? '주인' : '자동'} 실측 · {c.reason} {c.error}
      </p>)}
    </details>}
  </section>
}

function OwnerGate({ measure, active, due }: { measure: MeasureView; active?: EvalTrack; due: boolean }) {
  const approval = measure.owner_approval
  return <section className={column}>
    <h3 className="text-[15px] font-semibold">③ 주인 평가 시점</h3>
    <p className={due ? 'font-semibold text-wait' : 'text-muted-foreground'}>
      {due ? '지금 주인 확인이 필요합니다' : '지금은 직접 평가할 일이 없습니다'}
    </p>
    {active && <p>{active.id} · {active.owner_gate_summary}</p>}
    <ol className="list-decimal space-y-1 pl-4">
      <li>부문별 첫 자동 통과 때 한 번 확인합니다. 전체 승인 방식이면 모든 부문이 통과한 뒤 묻습니다.</li>
      <li>실패 한도에 닿거나 수리가 막혀 멈추면 진행 여부를 묻습니다.</li>
      <li>승인한 부문은 직접 다시 평가하기 전까지 자동으로 확인을 요청하지 않습니다.</li>
    </ol>
    {approval && <div className="flex flex-wrap gap-1">
      <span className={cn(badge, 'text-st-ready')}>m{approval.n} · {approval.head.slice(0, 8)} 승인됨</span>
      {approval.stale && <span className={badge}>이후 코드 변경됨</span>}
      {approval.note && <p className="w-full">{approval.note}</p>}
    </div>}
  </section>
}

function InspectionControls({ repo, head, live, disabled }: { repo: string; head: string; live: boolean; disabled: boolean }) {
  const [state, show] = useState<Inspection>()
  const [error, fail] = useState('')
  const [pending, wait] = useState(false)
  useEffect(() => {
    let active = true
    const load = () => void api.inspection(repo).then(v => { if (active) show(v) }).catch(() => {})
    load()
    const timer = setInterval(load, 4000)
    return () => { active = false; clearInterval(timer) }
  }, [repo, head, live])
  const close = state?.open
  async function toggle() {
    wait(true)
    fail('')
    try {
      const result = await api.inspection(repo, close ? 'close' : 'open', head)
      show(result)
      window.dispatchEvent(new Event('spec-changed'))
      if (result.url && result.open) window.open(result.url, '_blank', 'noopener,noreferrer')
    } catch (e) { fail(String(e)) } finally { wait(false) }
  }
  return <div className="flex min-w-0 flex-wrap items-center gap-2">
    <Btn disabled={pending || disabled} onClick={() => void toggle()}>
      {close ? '개발자 점검 창 닫기' : live ? '실측 멈추고 개발자 점검 창 열기' : '개발자 점검 창 열기'}
    </Btn>
    {pending && <span role="status">처리 중…</span>}
    {state?.url && <a href={state.url} target="_blank" rel="noreferrer" className="text-ok underline">점검 화면 보기</a>}
    {error && <p role="alert" className="text-warn">{error}</p>}
  </div>
}

const preStatus = { ...status, passed: '통과', stale: '재평가 필요' }
const display = (v: unknown) => typeof v === 'string' ? v : JSON.stringify(v)

function PreFailure({ error, exit_code, unverified_artifacts }: {
  error?: string; exit_code?: number; unverified_artifacts?: string[]
}) {
  if (!error) return null
  let cause = error
  let exit = exit_code == null ? '' : `명령 종료 코드 ${exit_code}`
  const files = unverified_artifacts ?? []
  // Older runs stored the command, report and file checks in one message.
  if (!exit && !unverified_artifacts) {
    const details = []
    for (const part of error.split(' · ')) {
      const file = /^필수 파일을 확인할 수 없습니다 — ([\w-]{1,64})$/.exec(part)
      if (file) files.push(file[1])
      else if (!exit && !details.length && /^명령 종료 코드 -?\d+$/.test(part)) exit = part
      else details.push(part)
    }
    cause = details.join(' · ') || exit || '필수 파일을 확인할 수 없습니다.'
  }
  return <div className="space-y-1 [overflow-wrap:anywhere]">
    <p role="alert" className="font-medium text-destructive">{cause}</p>
    {exit && exit !== cause && <p className="text-muted-foreground">{exit}</p>}
    {!!files.length && <p className="text-muted-foreground">확인하지 못한 필수 파일 · <code>{files.join(', ')}</code></p>}
  </div>
}

function PreMeasure({ view, act, busy }: {
  view: SpecView; act?: (fn: () => Promise<SpecView>) => Promise<boolean>; busy?: boolean
}) {
  const m = view.measure
  if (!m?.plan?.pre_measure?.length) return null
  return <section aria-label="사전 측정 평가" className="mt-3 space-y-3 border-y border-border p-4">
    <h3 className="text-[15px] font-semibold">사전 측정 평가</h3>
    <p className="text-muted-foreground">평가를 시작하면 외부 서비스 요금이 발생할 수 있습니다. 리뷰 전에 이 빌드의 모든 평가를 통과해야 합니다.</p>
    {m.plan.pre_measure.map(entry => {
      const state = m.pre_measure?.find(s => s.id === entry.id)
      const run = state?.run
      const live = state?.live ?? null
      const running = run?.status === 'running' && view.working === 'pre_measure'
      const badgeLabel = running && live ? PHASE_LABELS[live.phase] : run ? preStatus[run.status] : '실행 전'
      const waitReason = running && live?.phase === 'queued'
        ? (REASON_LABELS[live.reason_code] || live.reason || '자원이 비기를 기다리는 중') : ''
      const holders = running && live?.phase === 'queued' ? formatHolders(live.holders) : ''
      return <article key={entry.id} className="space-y-2 border-t border-border pt-3">
        <div className="flex flex-wrap items-center gap-2">
          <h4 className="font-semibold">{entry.what} · {entry.id}</h4>
          <span role="status" className={cn(badge, run?.status === 'passed' && 'text-st-ready', running && live?.phase === 'queued' && 'text-wait')}>
            {badgeLabel}
          </span>
          {act && view.stage === 'measure' && (running
            ? <Btn disabled={busy} onClick={() => void act(() => api.preMeasureStop(view.repo, m.head, run.n))}>평가 중단</Btn>
            : <Btn disabled={busy || !!view.working || !state || !!state.missing.length || !!view.oneshot.fix}
                onClick={() => void act(() => api.preMeasureStart(view.repo, m.head, entry.id))}>
                {run ? '다시 평가' : '평가 시작'}
              </Btn>)}
        </div>
        {running && live && (live.phase === 'queued' || live.queue_seconds > 0 || live.exec_seconds > 0) && (
          <p className="text-[12px] text-muted-foreground tabular-nums">
            {waitReason && <span>{waitReason}</span>}
            {live.queue_seconds > 0 && <span>{waitReason ? ' · ' : ''}대기 {formatSeconds(live.queue_seconds)}</span>}
            {live.exec_seconds > 0 && <span> · 실행 {formatSeconds(live.exec_seconds)}</span>}
            {holders && <span> · 점유: {holders}</span>}
          </p>
        )}
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          {entry.env.map(k => <span key={k} className={state?.missing.includes(k) ? 'text-wait' : 'text-muted-foreground'}>
            <code>{k}</code> · {!state ? '확인 중' : state.missing.includes(k) ? '입력 필요' : '준비됨'}
          </span>)}
        </div>
        {!!run?.summary && <p>{display(run.summary)}</p>}
        {!!run?.dataset_version && <p>데이터셋 버전 · {display(run.dataset_version)}</p>}
        {!!run?.metrics && (typeof run.metrics !== 'object' || Object.keys(run.metrics).length > 0)
          && <p>평가 지표 · <code>{display(run.metrics)}</code></p>}
        {run?.status === 'failed' ? <PreFailure {...run} />
          : run?.error && <p role="alert" className="text-destructive">{run.error}</p>}
        {run?.artifacts.map(file => <a key={file.id} className="block text-ok underline" download
          href={api.preArtifact(view.repo, run.n, file.id)}>{file.path} · {file.bytes.toLocaleString()}바이트</a>)}
      </article>
    })}
  </section>
}

export function OneshotEvalBoard({ view, act, busy, action }: {
  view: SpecView; action?: ReactNode; act?: (fn: () => Promise<SpecView>) => Promise<boolean>; busy?: boolean
}) {
  const [selected, select] = useState('')
  const m = view.measure
  if (!m || (!m.plan && !m.runs.length && !m.running)) return null
  const tracks = m.tracks ?? []
  const pipeline = ['tests', 'build', 'measure', 'review'].includes(view.stage) && !!m.head
    && (view.stage === 'measure' || !!m.runs.length || !!m.running)
  const showLast = view.stage === 'build' || view.stage === 'review' || view.working === 'build' || view.working === 'research'
  const last = m.runs.at(-1)
  const cut = m.cut_measures?.at(-1)
  const hasNewerStageTest = m.stage_test?.head === m.head && (!last || m.stage_test.ts > last.ts)
    && (!cut || m.stage_test.ts > cut.ts)
  const hasActiveCut = cut?.head === m.head && (!last || cut.ts > last.ts)
  const waiting = last?.head === m.head && last.mode === 'owner' && last.status === 'owner' && !last.owner
  const active = tracks.find(t => t.status === 'failed' || t.status === 'running') ?? tracks.find(t => t.status !== 'queued' && t.status !== 'approved')
  const track = tracks.find(t => t.id === selected) ?? active ?? tracks[0]
  const due = active?.status === 'needs_owner' || !!m.running?.approval ||
    (view.stage === 'measure' && !view.working && (!!view.stopped || view.waits))
  const policy = view.oneshot.ai_eval ?? 'auto'
  const spend = m.eval_spend
  return <section aria-label="평가 관제 보드" className="@container rounded-lg border border-border bg-card text-[13px] [overflow-wrap:anywhere]">
    <div className="flex flex-wrap items-baseline justify-between gap-2 px-4 pt-4">
      <h2 className="text-[15px] font-semibold">평가 관제 보드</h2>
      {action}
      {view.stage === 'measure' && m.head && m.plan && !!(m.plan.dev_ui || m.plan.app || m.plan.serve)
        && (!view.oneshot.built_head || m.head === view.oneshot.built_head)
        && <InspectionControls repo={view.repo} head={m.head} live={view.working === 'measure'}
          disabled={!!view.working && view.working !== 'measure'} />}
      {pipeline && <p className={due ? 'font-semibold text-wait' : 'text-muted-foreground'}>
        {due ? '지금 주인 확인 필요' : active?.owner_gate_summary || '전체 통과 후 주인 확인'}</p>}
      {spend && <p className="tabular-nums text-muted-foreground">
        구현 실측 API {dollars(spend.measured_usd)} · 평가 실비용 {dollars(spend.eval_usd)} · 구독 턴 {spend.subscription_calls}회
        {!!spend.unknown_calls && <> · 미보고 {spend.unknown_calls}회</>}
        {!!spend.estimated_usd && <> · 추정 {dollars(spend.estimated_usd)}</>}
        {!!spend.legacy_usd && ' · 구분할 수 없는 이전 비용 제외'}
      </p>}
    </div>
    {act && m.plan && ['tests', 'build', 'measure'].includes(view.stage) && <div className="flex flex-wrap items-center gap-3 px-4 pt-3 text-sm">
        <label className="flex items-center gap-2 font-medium">눈·귀 AI 평가
          <select className="h-9 rounded-md border border-input bg-background px-2" disabled={busy}
            value={policy} onChange={event => {
              const next = event.target.value as AiEvaluation
              void act(() => api.aiEvaluation(view.repo, m.head, next))
            }}>
            <option value="auto">자동</option><option value="on">켜기</option><option value="off">끄기</option>
          </select>
        </label>
        <p className="text-muted-foreground">
          {policy === 'auto' ? '글은 건너뛰고 계획에 지정된 소리·영상·이미지·화면을 평가합니다.'
            : policy === 'on' ? '계획에 지정된 글 평가도 실행합니다.' : '결과물의 AI 평가와 최소 점수 검사를 건너뜁니다.'}
          {' '}수치 검사, 광고 제작 중 검수와 직접 승인은 유지합니다. 설정을 바꾸면 이 프로젝트를 다시 실측해야 합니다.
        </p>
      </div>}
    <PreMeasure view={view} act={act} busy={busy} />
    {tracks.length > 0 && <div role="group" aria-label="평가 부문" className="flex flex-wrap gap-2 px-4 py-3">
      {tracks.map(t => <button key={t.id} type="button" aria-pressed={track === t} onClick={() => select(t.id)}
        className={cn('min-h-10 cursor-pointer rounded-md border border-border px-3 py-1 hover:bg-secondary focus-visible:outline-primary',
          track === t && 'border-primary bg-primary/10')}>
        <strong>{t.index}. {t.id}</strong>{' '}
        <span className={cn('text-muted-foreground', t.status === 'failed' && 'text-destructive',
          (t.status === 'needs_owner' || t.status === 'stale' || t.status === 'stopped') && 'text-wait',
          t.status === 'approved' && 'text-st-ready', t.status === 'running' && 'text-primary')}>{status[t.status]}</span>
        {' '}· {t.metrics_passed}/{t.metrics_total}
      </button>)}
    </div>}
    {m.stage_test?.head === m.head && !m.running && <p role="status" className="px-4 pb-2">
      최근 단독 테스트 · {m.stage_test.chapter_id} · {m.stage_test.stage_passed ? '통과' : '실패'}
      {' '}{m.stage_test.input_error?.why || m.stage_test.error}
    </p>}
    {pipeline && <OneshotChapters repo={view.repo} head={m.head} episode={track?.id}
      runN={m.running?.n ?? ((showLast || last?.head === m.head) && !hasActiveCut && !hasNewerStageTest ? last?.n ?? null : null)}
      stageTestTs={m.stage_test?.ts}
      live={view.working === 'measure'} missingInputs={m.plan?.inputs.some(x => !x.given)}
      locked={view.stage !== 'measure' || !!view.working || !m.plan || waiting} />}
    <details open={!pipeline}><summary className="cursor-pointer px-4 py-2">사전 테스트 · 평가 근거 · 주인 승인 기록</summary>
    <div className="grid gap-px border-t border-border bg-border *:bg-card @min-[40rem]:grid-cols-[1fr_1.45fr_1fr]">
      <Checks measure={m} />
      <Results key={track?.id} measure={m} track={track} />
      <OwnerGate measure={m} active={active} due={due} />
    </div></details>
  </section>
}
