import { useEffect, useState } from 'react'
import { Btn } from '@/components/Modal'
import { SwitchModels } from '@/components/OneshotModels'
import { Track } from '@/components/OneshotTrack'
import { OneshotEvalBoard } from '@/components/OneshotEvalBoard'
import { api, type Conflict, type Keep, type LivePhase, type MeasureInput, type MeasureRun, type Metric, type ScenarioApproval, type SpecView, type Step } from '@/lib/oneshot'
import { formatHolders, formatSeconds, PHASE_LABELS, REASON_LABELS } from '@/lib/resourceLabels'

type Act = (fn: () => Promise<SpecView>) => Promise<boolean>
const PAD = 'flex flex-col gap-4 px-10 py-6 max-[1500px]:px-7 max-[560px]:px-4'
const BOX = 'flex flex-col gap-3 rounded-lg border border-border bg-card px-5 py-4'
const VIDEO = /\.(mp4|webm)$/i

/** The two backend stages the owner acts in (`owns`): ruling between the builder and the review, and the
 *  measurement, running or waiting. */
export function DevLock({ view }: { view: SpecView }) {
  const configured = view.dev_lock?.configured
  const [pending, wait] = useState(false)
  const [error, fail] = useState('')
  if (!view.dev_lock?.required) return null
  async function save(pin?: string) {
    wait(true)
    fail('')
    try {
      await api.devLock(view.repo, pin)
      window.dispatchEvent(new Event('spec-changed'))
    } catch (e) { fail(String(e)) } finally { wait(false) }
  }
  return <form className="flex min-w-0 flex-wrap items-center gap-2 px-4 py-3 text-sm" onSubmit={event => {
    event.preventDefault()
    const form = event.currentTarget
    const pin = String(new FormData(form).get('pin'))
    form.reset()
    void save(pin)
  }}>
    <label className="flex min-w-0 flex-wrap items-center gap-2">출시용 개발자 PIN
      <input name="pin" type="password" autoComplete="new-password" required minLength={4} maxLength={128}
        className="min-w-0 rounded-md border border-border bg-background px-2 py-1" />
    </label>
    <span role="status" className={configured ? 'text-ok' : 'text-wait'}>{configured ? '설정됨' : '출시 전 설정 필요'}</span>
    <Btn type="submit" disabled={pending}>{configured ? 'PIN 변경' : 'PIN 저장'}</Btn>
    {configured && <Btn type="button" disabled={pending} onClick={() => void save()}>PIN 삭제</Btn>}
    {error && <p role="alert" className="text-warn">{error}</p>}
  </form>
}

export function Owner({ repo, view, busy, act }: { repo: string; view: SpecView; busy: boolean; act: Act }) {
  if (view.stage === 'conflict') return <Conflicts repo={repo} view={view} busy={busy} act={act} />
  if (view.working) return <Track view={view} act={view.working === 'measure' ? undefined : act} busy={busy}
    halt={<Measuring repo={repo} view={view} busy={busy} act={act} />} />
  return <Measure repo={repo} view={view} busy={busy} act={act} />
}

/** The real measurement between the backend's build and its review (`tool/main/oneshot_measure.py`). The build
 *  agent wrote every step below; the owner follows them one window at a time and pastes what the last step names
 *  into its box. The server offers a direct verdict for a complete automated pass. Live checks still run with
 *  the owner before approval. A stop shows above. A new value for a wrong input
 *  measures again at once, and the button keeps it as it is. */
function Measure({ repo, view, busy, act }: { repo: string; view: SpecView; busy: boolean; act: Act }) {
  const m = view.measure
  if (!m) return null
  const last = m.runs.at(-1)
  const current = last && last.head === m.head && last.n !== view.oneshot.measure_restart_after ? last : undefined
  const history = current ? m.runs.slice(0, -1) : m.runs
  const direct = m.next === 'decide'
  const waiting = !!current && (direct || verdictDue(current))
  // Stopped at the cap: the button hands it to the build agent, no input needed. An input an earlier version
  // disputed this way is the owner's to answer: measured again first.
  const failed = current?.status === 'failed' && !current.input_error
  // A new value measures again at once; with none changed since, this button keeps the value (`kept_input`).
  const disputed = current?.status === 'input' && (view.oneshot.input_since ?? 0) < current.n
  const review = m.next === 'review'
  const prePending = m.pre_measure?.some(e => e.run?.status !== 'passed') ?? false
  const continuing = review && (prePending || !!view.working) && !failed && !disputed
  const missing = failed || review ? [] : m.plan?.inputs.filter((x) => !x.given) ?? []
  const owner = m.next === 'owner'
  const policy = view.oneshot.ai_eval ?? 'auto'
  return (
    <div className={PAD}>
      <header className="flex flex-col gap-1">
        <h1 className="text-xl font-semibold">{view.active_slice && <>{view.active_slice} · </>}진짜 환경 실측</h1>
        <p className="text-muted-foreground">
          백엔드가 빌드 검사를 통과했다 (<span className="font-mono">{m.head.slice(0, 12)}</span>). 리뷰 전에 진짜 서비스에 붙여 돌려 본다.
          {m.pr && <> 코드는 <a className="underline" href={m.pr.url} target="_blank" rel="noreferrer">PR #{m.pr.number}</a> 초안에 올라가 있다.</>}
        </p>
      </header>
      <DevLock key={repo} view={view} />
      <OneshotEvalBoard view={view} act={act} busy={busy} action={m.plan && <div className="flex flex-wrap items-center gap-3">
        {continuing ? <span role="status">{prePending ? '사전 평가 통과 후 자동으로 리뷰를 시작합니다.' : '리뷰를 시작합니다.'}</span>
        : <Btn tone={direct ? undefined : 'wait'} disabled={busy || !!view.working || missing.length > 0 || (waiting && !direct) || (review && prePending)}
          onClick={() => void act(() => api.measureStart(repo, m.head, current?.n ?? 0))}>
          {failed ? '빌드 에이전트에게 고치게 하기' : disputed ? '이 값이 맞다 — 빌드 에이전트에게 고치게 하기'
            : review ? '리뷰 재개' : direct ? '직접 다시 실측 (선택)' : owner ? '주인 실측 시작' : '자동 실측 시작'}</Btn>}
        {missing.length > 0 && <span className="text-wait">아직 넣지 않은 값: {missing.map((x) => x.id).join(', ')}</span>}
      </div>} />
      {view.stopped && (
        <p role="alert" className="rounded-md bg-wait/10 px-3 py-2">{view.stopped.detail}</p>
      )}
      {view.switchable && (   // a repair after this stop may want another build model (plan 21a)
        <div className="flex"><SwitchModels current={view.oneshot.models} lost={view.lost} busy={busy}
          save={(models) => act(() => api.switchModels(repo, models))} /></div>
      )}
      {m.error && (
        <div role="alert" className="flex flex-col items-start gap-2 rounded-md bg-destructive/10 px-3 py-2">
          <p>실측 계획을 읽지 못했다 — {m.error}</p>
          <Btn tone="wait" disabled={busy || !!view.working}
            onClick={() => void act(() => api.measureStart(repo, m.head))}>빌드 에이전트에게 계획을 고치게 하기</Btn>
        </div>
      )}
      {m.plan && <>
        {m.plan.inputs.length > 0 && (
          <details open={m.plan.inputs.some(x => !x.given)}><summary className="cursor-pointer">넣을 값 · 입력 안내</summary>
          <section aria-label="넣을 값" className="flex flex-col gap-3">
            <h2 className="text-[15px] font-semibold">1. 넣을 값 — 순서대로 따라 한다</h2>
            {m.plan.inputs.map((x) => <Input key={`${m.head}-${x.id}-${x.env}`} repo={repo} head={m.head} x={x} busy={busy} act={act} />)}
          </section></details>
        )}
        <section aria-label="실측" className={BOX}>
          <h2 className="text-[15px] font-semibold">
            {review ? '2. 실측 완료' : direct ? '2. 자동 실측 통과' : waiting ? '2. 주인 실측 — 판정을 기다린다' : owner ? '2. 주인 실측 — 한 번만 한다' : '2. 자동 실측 — 서버가 먼저 잰다'}</h2>
          {review ? <p>{m.plan.episodes.length ? '이전에 주인 실측을 승인했고 수정된 빌드도 자동 실측을 통과했다.' : '이 조각은 별도 실측이 없다.'}</p>
            : direct ? <p>모든 항목을 통과했습니다. 아래 결과를 확인하고 바로 승인하거나 거절할 수 있습니다. 다시 실측하면 외부 서비스 이용료가 추가로 발생할 수 있습니다.</p>
            : waiting ? <p>주인 실측이 끝났다. 아래 결과를 보고 듣고, 승인하거나 거절한다.</p> : owner ? <>
            <p>사람이 필요 없는 항목은 서버가 모두 통과시켰다. {m.plan.app
              ? '이제 통과한 그 PC 프로그램이 이 화면에 뜨고 소리가 난다. 직접 보고 듣는다.'
              : '이제 서버가 백엔드를 다시 띄우고, 사람이 필요한 항목까지 잰다. 끝나면 클립을 직접 듣는다.'}</p>
            {m.plan.during.length > 0 && <><p>[주인 실측 시작]을 누른 뒤, 도는 동안 이것을 한다:</p><Steps steps={m.plan.during} /></>}
          </> : (
            <p>{m.plan.app ? '자동 실측과 직접 실측 모두 내 화면에 실제 PC 프로그램 창이 뜬다. 빌드 검사 창은 보이지 않는다.'
              : '서버가 이 PC 에서 백엔드를 띄워 사람이 필요 없는 항목을 혼자 잰다.'}
              {' '}통과하지 못한 항목은 빌드 에이전트가 고치고 서버가 다시 잰다. 이미 주인 승인을 받았다면 통과 후 바로 리뷰로 넘어간다.
              {policy !== 'off' && m.plan.listen && !m.plan.episodes.some(e => e.evaluation) && ('silent' in m.plan.listen
                ? ` 결과물에 소리가 없어 귀가 듣지 않는다 — ${m.plan.listen.silent}`
                : ' 결과물의 소리는 서버의 귀가 처음부터 끝까지 듣고, 귀가 들은 큰 문제도 실패로 센다.')}
              {policy !== 'off' && m.plan.watch && !m.plan.episodes.some(e => e.evaluation) && ('no_video' in m.plan.watch
                ? ` 결과물에 영상이 없어 눈이 보지 않는다 — ${m.plan.watch.no_video}`
                : ` 서버의 눈이 ${m.plan.watch.what} 영상을 보고, 시각적 근거가 있는 큰 문제도 실패로 센다.`)}</p>
          )}
          <p className="text-muted-foreground">진짜 서비스로 실제 입력 전체를 잰다. 에피소드 {m.plan.episodes.length}개를 차례로 돌고,
            실패한 에피소드에서 멈춘다. 수정 후에는 지정된 범위를 다시 재고, 일부만 확인한 경우 전체를 다시 검증한다.
            {m.episode_from && <> 마지막 실패 지점은 <span className="font-mono">{m.episode_from}</span>입니다.</>}</p>
          {m.plan.episodes.some(e => e.evaluation) && <details>
            <summary className="cursor-pointer">시나리오별 평가 방법</summary>
            <ul className="mt-2 flex flex-col gap-2">{m.plan.episodes.map(({ id, what, evaluation: rule }) => {
              if (!rule) return null
              const retry = rule.retry
              return <li key={id}><strong>{id}</strong> · {what}
                <p>{({ metrics: '수치', text: '글', image: '이미지', ui: '화면', video: '영상', audio: '음성', video_audio: '영상과 음성' } as Record<string, string>)[rule.target]} · {rule.gate === 'owner' ? '직접 승인' : rule.gate === 'ai_owner' ? 'AI 평가 후 직접 승인' : rule.gate === 'ai' ? 'AI 평가' : '자동 검사'}
                  {rule.ai_skipped && ' · AI 평가 생략'}{rule.min_score && ` · 항목별 ${rule.min_score}점 이상`} · 재실측 {retry === 'all' ? '전체' : Array.isArray(retry) ? `${retry.join(', ')} 및 실패 지점부터` : '실패 지점부터'}</p>
                {rule.criteria.length > 0 && <p className="text-muted-foreground">{rule.criteria.join(' · ')}</p>}
              </li>
            })}</ul>
          </details>}
          <details><summary className="cursor-pointer">전체 지표 {m.plan.metrics.length}개</summary><Metrics run={current} plan={m.plan.metrics} /></details>
        </section>
      </>}
      {current && current.status !== 'input' && <details open={waiting}>
        <summary className="cursor-pointer">{current.n}회차 결과 · {said(current)}</summary>
        <Result local={!!view.oneshot.revision} repo={repo} run={current} waiting={waiting} busy={busy || !!view.working} act={act} prePending={prePending} /></details>}
      {history.length > 0 && (
        <details className="text-muted-foreground">
          <summary>지난 실측 {history.length}회</summary>
          <ul className="mt-2 flex flex-col gap-1">
            {history.map((r) => <li key={r.n}>{r.n}회 · <span className="font-mono">{r.head.slice(0, 12)}</span> · {said(r)}</li>)}
          </ul>
        </details>
      )}
    </div>
  )
}

const videoLabels: Record<string, string> = {
  narrative_arc: '서사 흐름', visual_variety: '화면 다양성', motion_quality: '움직임', product_fidelity: '대상 충실도', ad_impact: '전달력',
}

function ApproveScenario({ repo, pending, act, busy }: { repo: string; pending: ScenarioApproval; act: Act; busy: boolean }) {
  const [note, setNote] = useState('')
  const submit = (approve: boolean) => void act(() => api.scenarioDecide(repo, pending.key, approve, note))
  return <section className="flex flex-col gap-3" aria-label="시나리오 승인">
    <h3 className="font-semibold">다음 단계로 넘어가기 전에 결과를 확인해 주세요.</h3>
    <ul>
      {pending.criteria.map((c, i) => <li key={i}>{c} {pending.scores[`c${i + 1}`] != null && `· ${pending.scores[`c${i + 1}`]}점`}</li>)}
      {Object.entries(videoLabels).map(([key, label]) => pending.scores[key] != null &&
        <li key={key}>{label} · {pending.scores[key]}점</li>)}
    </ul>
    {pending.files.map(kind => {
      const src = api.scenarioFile(repo, pending.key, kind)
      if (kind === 'listen') return <audio key={kind} controls src={src} aria-label="평가할 소리" />
      if (kind === 'reference' || pending.target === 'image' || pending.target === 'ui')
        return <img key={kind} src={src} className="max-h-[55vh] object-contain" alt={kind === 'reference' ? '참조 이미지' : '평가할 화면'} />
      if (pending.target === 'text') return <iframe key={kind} title="평가할 글" sandbox="" className="h-72 bg-white" src={src} />
      return <video key={kind} controls src={src} className="max-h-[55vh]" aria-label="평가할 영상" />
    })}
    <ul>{pending.metrics.map(m => <li key={m.id}>{m.what} · {String(m.value)} {m.unit}</li>)}</ul>
    <label>검수 메모 (거절 시 필수)
      <textarea maxLength={2000} value={note} onChange={e => setNote(e.target.value)} rows={2}
        className="mt-1 w-full rounded-md border border-border bg-background p-2" />
    </label>
    <div className="flex gap-2">
      <Btn tone="wait" disabled={busy} onClick={() => submit(true)}>승인하고 계속</Btn>
      <Btn disabled={busy || !note.trim()} onClick={() => submit(false)}>거절하고 수정 요청</Btn>
    </div>
  </section>
}

/** The running measurement, shown with the track: which one, since when and for how long, what it measures and
 *  what follows, so a measurement with no window still reads as running. The owner's `during` steps stay in view. */
function Measuring({ repo, view, busy, act }: { repo: string; view: SpecView; busy: boolean; act: Act }) {
  const m = view.measure
  const plan = m?.plan
  const during = plan?.during ?? []
  const run = m?.running
  const owner = (run?.mode ?? m?.next) === 'owner'
  const now = useNow(run ? 1000 : 0)
  const [bestLive, setBestLive] = useState<LivePhase | null>(null)
  if (view.working === 'pre_measure') return null
  if (view.working !== 'measure') return <section aria-label="실측 중" className={BOX}><p>{view.working === 'triage'
    ? '명세 모델이 주인의 결함 보고를 읽기 전용으로 해석하는 중이다. 끝나면 구조화된 결함 브리프를 들고 빌드 에이전트가 바로 수리를 시작한다.'
    : view.working === 'build'
      ? '실측에서 나온 문제를 빌드 에이전트가 이 단계 안에서 고치는 중이다. 고친 커밋이 빌드 검사를 통과하면 서버가 바로 다시 잰다.'
      : view.working === 'research'
        ? '같은 이유로 수리가 계속 막혀, 서버가 딥서칭으로 원인을 찾는 중이다. 끝나면 그 답을 들고 빌드 에이전트가 바로 다시 고친다.'
        : 'PR 초안을 올리는 중이다.'}</p></section>
  const episode = plan?.episodes.find((e) => e.id === run?.episode)
  const gone = run ? Math.max(0, Math.floor(now / 1000 - run.ts)) : 0
  const measured = (plan?.metrics ?? []).filter((x) => owner || !x.person)
  const incoming = run?.live ?? null
  if (incoming && (!bestLive || incoming.attempt !== bestLive.attempt || incoming.generation > bestLive.generation)) {
    setBestLive(incoming)
  }
  const live = incoming && bestLive && bestLive.attempt === incoming.attempt && incoming.generation < bestLive.generation
    ? bestLive : incoming
  const waitText = live?.phase === 'queued'
    ? (REASON_LABELS[live.reason_code] || live.reason || '자원이 비기를 기다리는 중')
    : ''
  const holdersText = live?.phase === 'queued' ? formatHolders(live.holders) : ''
  return (
    <section aria-label="실측 중" className={BOX}>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-[15px] font-semibold">
          {view.active_slice && <>{view.active_slice} · </>}
          {run?.chapter_id ? `${run.n}회차 · ${run.chapter_id} 단독 테스트 중`
            : run ? `${run.n}회차 ${owner ? '주인' : '자동'} 실측 중` : '실측을 준비하는 중'}</h2>
        <Btn disabled={busy} onClick={() => void act(() => api.measureStop(repo))}>멈춤</Btn>
      </div>
      {run ? (
        <p className="tabular-nums">
          {clock(run.ts)}에 시작 · {span(gone)} 지났다
          {episode && <> · 에피소드 <span className="font-mono">{episode.id}</span> — {episode.what}</>}
          {run.approval ? ' · 승인 대기 중'
            : live ? <>
              {' · '}<span className="rounded bg-secondary px-1.5 py-0.5 text-xs font-medium">{PHASE_LABELS[live.phase]}</span>
              {live.queue_seconds > 0 && <> · 대기 {formatSeconds(live.queue_seconds)}</>}
              {live.exec_seconds > 0 && <> · 실행 {formatSeconds(live.exec_seconds)}</>}
              {waitText && <> · {waitText}</>}
              {holdersText && <> · 점유: {holdersText}</>}
            </>
            : run.ended ? ' · 재기는 끝났고 프로그램을 닫고 결과를 모으는 중' : run.cut ? ''
            : run.gpu != null ? ` · 자원 대기 중 — ${typeof run.gpu === 'number' ? `앞에 ${run.gpu}개` : run.gpu}`
            : ' · 프로그램을 띄우는 중'}
          {episode && run.cut && !run.ended && !run.approval && <> · 끝날 때까지 기다린다. 출력이 {episode.minutes}분 동안 전혀 없을 때만 멈춘 것으로 보고 끊는다.</>}
        </p>
      ) : <p>PR 초안과 넣은 값을 확인하는 중이다. 곧 시작한다.</p>}
      {!run?.approval && <OneshotEvalBoard view={view} />}
      {run?.approval ? <ApproveScenario key={run.approval.key} pending={run.approval} repo={repo} act={act} busy={busy} /> :
      <p>{!owner ? (plan?.app
        ? '내 화면에 실제 PC 프로그램을 띄워 자동 실측 중이다. 소리는 설정의 「실측 프로그램 소리 끄기」를 따른다.'
        : '서버가 백엔드를 띄워 혼자 잰다. 할 일은 없다.')
        : run?.ended ? '재기는 끝났다. 더 할 일은 없다. 결과가 뜨기를 기다린다.'
          : !run?.cut ? '아직 할 일은 없다. 실측이 시작되면 이 줄이 바뀐다.'
            : plan?.app ? '화면에 뜬 프로그램을 보고 소리를 듣는다.' : '아래 단계를 한다.'}</p>}
      {run?.approval && <OneshotEvalBoard view={view} />}
      {owner && !run?.ended && during.length > 0 && <>   {/* now only once the script runs, which opens what they need */}
        <p>{run?.cut ? '지금 할 일:' : '프로그램이 뜨고 실측이 시작되면 할 일:'}</p><Steps steps={during} /></>}
      {measured.length > 0 && (
        <details>
          <summary className="cursor-pointer">재는 항목 {measured.length}개</summary>
          <ul className="mt-2 flex flex-col gap-1 text-muted-foreground">
            {measured.map((x) => <li key={x.id}><span className="font-mono">{x.id}</span> {x.what}</li>)}
          </ul>
        </details>
      )}
      <p className="text-muted-foreground">{run?.chapter_id ? '단독 테스트만으로 전체 실측을 승인하지 않습니다.' : owner
        ? `끝나면: 모든 항목이 기준을 넘으면 ${plan?.clips ? '결과와 클립이 이 화면에 뜨고, 보고 들은 뒤' : '결과가 이 화면에 뜨고, 본 뒤'} 승인하거나 거절한다. 어느 항목이든 기준에 못 미치면 판정 없이 빌드 에이전트가 고친다.`
        : '모두 통과하면 결과를 확인하고 승인할 수 있다. 직접 확인할 항목이 있으면 주인 실측을 먼저 진행한다. 이미 승인했다면 바로 리뷰로 넘어간다.'}
        {' '}실패가 회차 한도에 닿거나 스크립트가 넣은 입력이 틀렸다고 하면 멈추고, 이 화면 위에 이유와 누를 버튼이 뜬다.</p>
    </section>
  )
}

/** The current time, ticking every `ms` (0: never), for a running clock. */
function useNow(ms: number) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!ms) return
    const t = setInterval(() => setNow(Date.now()), ms)
    return () => clearInterval(t)
  }, [ms])
  return now
}

const clock = (ts: number) => new Date(ts * 1000).toLocaleTimeString('ko-KR', { hour: '2-digit', minute: '2-digit' })
const span = (s: number) => s < 60 ? `${s}초` : `${Math.floor(s / 60)}분 ${s % 60}초`

function Steps({ steps }: { steps: Step[] }) {
  return (
    <ol className="flex flex-col gap-2">
      {steps.map((s, i) => (
        <li key={i} className="grid grid-cols-[2rem_1fr] gap-x-2 rounded-md bg-secondary/40 px-3 py-2">
          <span className="font-mono text-muted-foreground">{i + 1}</span>
          <div className="flex flex-col gap-1">
            <span className="text-[13px] text-muted-foreground">창: {s.window}</span>
            {s.url && <a className="self-start break-all underline" href={s.url} target="_blank" rel="noreferrer">이 페이지 열기 — {s.url}</a>}
            <span>{s.do}</span>
            <span className="text-muted-foreground">그러면: {s.see}</span>
            {s.copy && <span className="font-medium">이 화면의 「{s.copy}」를 복사해 아래 칸에 붙여 넣는다.</span>}
          </div>
        </li>
      ))}
    </ol>
  )
}

export function Input({ repo, head, x, busy, act }: { repo: string; head: string; x: MeasureInput; busy: boolean; act: Act }) {
  const [value, setValue] = useState('')
  const [open, setOpen] = useState(!x.given)
  const label = `${x.id} ${x.what}`
  async function send() {
    if (await act(() => api.measureGive(repo, head, x, value))) { setValue(''); setOpen(false) }
  }
  return (
    <article className={BOX}>
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-mono">{x.id}</span>
        <span className="font-medium">{x.what}</span>
        <span className="text-muted-foreground">{x.kind === 'secret'
          ? <><code>{x.env}</code> · 비밀 값 · Windows 자격 증명 관리자에만 들어간다</> : '보통 값'}</span>
        <span role="status" className={x.given ? 'text-st-ready' : 'text-wait'}>{x.given ? '넣음' : '없음'}</span>
        {x.given && <Btn tone="ghost" onClick={() => setOpen(!open)}>{open ? '안내 접기' : '안내 보기'}</Btn>}
      </div>
      {open && <Steps steps={x.guide} />}
      <form className="flex items-center gap-2" onSubmit={(e) => { e.preventDefault(); void send() }}>
        <input aria-label={`${label} 값`} value={value} onChange={(e) => setValue(e.target.value)}
          type={x.kind === 'secret' ? 'password' : 'text'} autoComplete="off" spellCheck={false}
          placeholder={x.given ? '바꾸려면 새 값을 붙여 넣는다' : `「${x.guide.at(-1)?.copy ?? '값'}」를 여기에 붙여 넣는다`}
          className="min-w-0 flex-1 rounded-md border border-input bg-background px-2 py-1 text-foreground max-[560px]:text-base" />
        <Btn type="submit" tone="primary" disabled={busy || !value.trim()} aria-label={`${label} 넣기`}>넣기</Btn>
        {x.given && <Btn tone="ghost" disabled={busy} aria-label={`${label} 지우기`}
          onClick={() => void act(() => api.measureTakeBack(repo, head, x))}>지우기</Btn>}
      </form>
    </article>
  )
}

const shown = (v: unknown) => v === null || v === undefined ? '—' : typeof v === 'boolean' ? (v ? '예' : '아니오') : String(v)

function Metrics({ run, plan }: { run?: MeasureRun; plan: Metric[] }) {
  const rows = run?.metrics ?? plan.map((m) => ({ ...m, value: null, ok: false }))
  return (
    <table className="w-full text-left">
      <thead className="text-[13px] text-muted-foreground">
        <tr><th className="py-1 pr-3 font-normal">잴 것</th><th className="pr-3 font-normal">기준</th>
          {run?.metrics && <><th className="pr-3 font-normal">잰 값</th><th className="font-normal">결과</th></>}</tr>
      </thead>
      <tbody>
        {rows.map((m) => (
          <tr key={m.id} className="border-t border-border">
            <td className="py-1 pr-3">{m.what} <span className="text-muted-foreground">({m.requirements.join(', ')})</span>
              {m.person && <span className="ml-1 text-wait">· 사람 필요</span>}</td>
            <td className="pr-3 font-mono">{m.pass.op} {shown(m.pass.value)}{m.unit}</td>
            {run?.metrics && <><td className="pr-3 font-mono">{shown(m.value)}{m.value !== null ? m.unit : ''}</td>
              {run.mode === 'auto' && m.person && !m.ok
                ? <td className="text-muted-foreground">주인 실측에서</td>
                : <td className={m.ok ? 'text-st-ready' : 'text-destructive'}>{m.ok ? '통과' : '실패'}</td>}</>}
          </tr>
        ))}
      </tbody>
    </table>
  )
}

/** The owner's own measurement, waiting for their verdict: a result from before the server measured first
 *  (no `mode`) is never one (`oneshot_measure.waiting`). */
const verdictDue = (r: MeasureRun) => r.status === 'owner' && r.mode === 'owner' && !r.owner

const said = (r: MeasureRun) => (r.status === 'stage' ? `${r.chapter_id} 단독 테스트 ${r.stage_passed ? '통과' : '실패'}`
  : r.status === 'infra_degraded' ? '외부 서비스 장애 · 복구 후 재측정'
  : r.owner ? (r.owner.approve ? '주인 승인' : '주인 거절')
  : r.status === 'owner' ? (r.mode === 'owner' ? '판정 기다림' : '판정하지 않음 — 자동 실측부터 다시') : r.status === 'passed' ? '자동 실측 통과'
    : r.status === 'episodes' ? `${r.from ?? ''}부터 통과 — 처음부터 전체를 다시 잰다`
    : r.status === 'input' ? '넣은 값이 틀렸다고 함 — 주인에게 묻는다' : r.status === 'stale' ? '판정하지 않음'
      : r.mode === 'auto' ? '자동 실측 실패 — 빌드가 고친다' : '실패 — 빌드가 고친다') + (r.comment_error ? ` · ${r.comment_error}` : '')

function Result({ repo, run, waiting, busy, act, prePending, local }: { local: boolean; repo: string; run: MeasureRun; waiting: boolean; busy: boolean; act: Act; prePending: boolean }) {
  const [note, setNote] = useState('')
  return (
    <section aria-label="실측 결과" className={BOX}>
      <h2 className="text-[15px] font-semibold">3. 결과 — {run.n}회째 · {said(run)}</h2>
      {run.error && <p role="alert" className="rounded-md bg-destructive/10 px-3 py-2">{run.error}</p>}
      {!!run.episodes?.length && (
        <p className="tabular-nums">에피소드: {run.episodes.map((e) => `${e.id} ${e.ok ? '통과' : '실패'}`).join(' → ')}
          {run.episode && <> · <span className="font-mono">{run.episode}</span>에서 멈췄다</>}</p>
      )}
      {run.episodes?.map(e => e.latency_retry && <p key={e.id} className="text-muted-foreground">
        {e.id} · 첫 실측에서 {Object.entries(e.latency_retry.timings).map(([k, v]) => `${k} ${v}초`).join(', ')}로
        {' '}기준 {e.latency_retry.max_step_seconds}초를 넘어 이 에피소드만 한 번 더 실측했습니다.
      </p>)}
      {run.notes && <p className="whitespace-pre-wrap">{run.notes}</p>}
      {run.ear && <p aria-label="소리 평가 결과">귀 · {run.ear.model} · {run.ear.windows}개 구간
        {' '}· 큰 문제 {run.ear.majors}개 · 작은 문제 {run.ear.minor}개</p>}
      {run.episodes?.map(e => (e.eye || e.owner || e.ear) && <details key={e.id}>
        <summary className="cursor-pointer">{e.id} 평가 결과 {e.owner && (e.owner.approve ? '· 직접 승인' : '· 거절')}</summary>
        {e.owner?.note && <p>{e.owner.note}</p>}
        {e.ear && <p>소리에서 확인한 큰 문제 {e.ear.majors}개</p>}
        {e.eye?.scores && Object.entries(e.eye.scores).map(([k, v]) => <p key={k}>{e.eye?.rubric?.[k] ?? k} · {v}점</p>)}
      </details>)}
      {run.eye && <div className="flex min-w-0 flex-col gap-2" aria-label="영상 평가 결과">
        <p className="flex flex-wrap items-center gap-2">평가 모델 · {run.eye.model}
          <span className="rounded bg-secondary px-2 py-0.5 text-[12px]">
            {run.eye.episode && `${run.eye.episode} · `}{({ native_video: '네이티브 영상', frame_sequence: '프레임 시퀀스', frames_audio: '프레임과 소리', ui: '화면', image: '이미지', text: '글' })[run.eye.backend]}</span>
          <span>{run.eye.windows}개 구간 · 큰 문제 {run.eye.majors}개 · 작은 문제 {run.eye.minor}개</span>
        </p>
        {run.eye.scores && <dl className="flex flex-wrap gap-x-4 gap-y-1 text-[13px]">
          {Object.entries(run.eye.scores).map(([key, score]) => <div key={key} className="flex gap-1">
            <dt>{run.eye?.rubric?.[key] ?? videoLabels[key] ?? key}</dt>
            <dd>{score}/5</dd></div>)}
        </dl>}
        {run.eye.major.length > 0 && <details>
          <summary className="cursor-pointer">눈이 본 큰 문제 {run.eye.majors}개{run.eye.majors > run.eye.major.length ? ` 중 ${run.eye.major.length}개` : ''}</summary>
          <ul className="mt-2 flex flex-col gap-3 break-words">
            {run.eye.major.map((f, i) => <li key={i}>
              <p>{f.start}–{f.end}초 · {f.stage ?? f.kind} — {f.watched}</p>
              <p className="text-muted-foreground">본 것: {f.seen}<br />기대: {f.expected}</p>
            </li>)}
          </ul>
        </details>}
      </div>}
      {!!run.clips?.length && (
        <div className="flex flex-col gap-2">
          <p>만든 소리와 화면을 직접 들어 본다:</p>
          {run.clips.map((c) => VIDEO.test(c)
            ? <video key={c} controls preload="metadata" src={api.clip(repo, run.n, c)} className="max-w-full rounded-md" aria-label={c} />
            : <div key={c} className="flex flex-wrap items-center gap-2"><span className="font-mono text-[13px]">{c}</span>
                <audio controls preload="metadata" src={api.clip(repo, run.n, c)} aria-label={c} /></div>)}
        </div>
      )}
      {run.status === 'failed' && <p className="text-muted-foreground">빌드 에이전트가 통과하지 못한 항목만 받아 고치고, 서버가 고친 커밋으로 다시 잰다.</p>}
      {waiting && (
        <form className="flex flex-col gap-2" onSubmit={(e) => e.preventDefault()}>
          <label className="flex flex-col gap-1">
            <span>확인 의견 (거절하면 무엇이 틀렸는지 꼭 적는다)</span>
            <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={3} maxLength={2000}
              className="rounded-md border border-input bg-background px-2 py-1 text-foreground max-[560px]:text-base" />
          </label>
          <div className="flex flex-wrap gap-2">
            {prePending && <span className="text-wait">사전 측정 평가를 통과하면 승인할 수 있습니다.</span>}
            <Btn tone="wait" disabled={busy || prePending} onClick={() => void act(() => api.measureDecide(repo, run, true, note))}>{local ? '실측 승인 · 리뷰 통과 후 PR 게시' : '승인 — 리뷰로'}</Btn>
            <Btn tone="danger" disabled={busy || !note.trim()}
              onClick={() => void act(() => api.measureDecide(repo, run, false, note))}>거절 — 빌드가 고친다</Btn>
          </div>
        </form>
      )}
    </section>
  )
}

const WHY: Record<Conflict['why'], string> = {
  replaced: '빌더가 이 영역의 방식을 한 번 통째로 바꿨는데도 리뷰가 또 거절했다.',
  answered: '빌더가 두 회차 동안 증거와 고정 테스트로 답했는데도 리뷰가 또 거절했다.',
  stalled: '이전 결정 뒤에도 같은 영역이 반복 거절되어 수렴하지 않고 있다.',
}
/** Autonomous conflict arbitration surface: technical disputes stay with the RRSI-aware arbiter; the owner only
 *  picks product-policy options explicitly escalated by the arbiter (no inconsistent "reviewer vs builder" picking). */
function Conflicts({ repo, view, busy, act }: { repo: string; view: SpecView; busy: boolean; act: Act }) {
  const conflicts = view.oneshot.conflicts ?? []
  const head = view.oneshot.reviews?.at(-1)?.head ?? ''
  // choice: either an arbiter_options index (`0..3`) or `'custom'` (direct owner product instruction).
  const [picked, setPicked] = useState<Record<string, { choice?: number | 'custom'; note: string }>>({})
  const arbitrating = view.working === 'arbiter'
  const hasPolicyChoices = conflicts.length > 0 && conflicts.every((c) => (c.arbiter_options?.length ?? 0) >= 2)
  const resolved = (c: Conflict): { keep: Keep; note: string } | null => {
    const cur = picked[c.key]
    if (!cur) return null
    if (cur.choice === 'custom') {
      const note = cur.note.trim()
      return note ? { keep: 'owner', note } : null
    }
    if (typeof cur.choice === 'number') {
      const opt = c.arbiter_options?.[cur.choice]
      if (!opt) return null
      const extra = cur.note.trim()
      return { keep: opt.keep, note: extra ? `${opt.note}\n\n추가 지시: ${extra}` : opt.note }
    }
    return null
  }
  const ready = conflicts.length > 0 && conflicts.every((c) => resolved(c) !== null)
  const set = (key: string, part: { choice?: number | 'custom'; note?: string }) =>
    setPicked((p) => ({ ...p, [key]: { note: p[key]?.note ?? '', choice: p[key]?.choice, ...part } }))
  return (
    <div className={PAD}>
      <header className="flex flex-col gap-1">
        <h1 className="text-xl font-semibold">
          {arbitrating ? '충돌 자동 중재 중' : hasPolicyChoices ? '제품 정책 선택' : '충돌 자동 중재 대기'}
        </h1>
        <p className="text-muted-foreground">
          {arbitrating
            ? '독립 중재 에이전트가 양쪽 근거·코드·RRSI 이력을 검토해 기술적 결정을 내리고 있습니다. 제품 정책 선택만 주인에게 묻습니다.'
            : hasPolicyChoices
              ? '중재 에이전트가 제품·요구사항 방향 선택이 필요하다고 판단한 항목입니다. 아래 선택지 중 하나를 골라 주세요.'
              : '기술 갈등은 사람이 리뷰어·빌더를 임의로 고르지 않고 중재 에이전트가 RRSI 이력을 바탕으로 일관되게 결정합니다.'}
        </p>
      </header>
      {conflicts.map((c) => {
        const opts = c.arbiter_options ?? []
        const cur = picked[c.key]
        return (
          <article key={c.key} className={BOX}>
            <h2 className="text-[15px] font-semibold">{c.area}</h2>
            <p className="text-muted-foreground">{WHY[c.why]}</p>
            {c.arbiter_note && (
              <p className="rounded-md border border-border bg-secondary/40 px-3 py-2 text-sm">
                <span className="font-medium">중재 에이전트 분석: </span>{c.arbiter_note}
              </p>
            )}
            {c.arbiter_error && (
              <p className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm text-destructive">
                자동 중재 실행 오류: {c.arbiter_error}
              </p>
            )}
            <details className="rounded-md border border-border/60 px-3 py-2">
              <summary className="cursor-pointer text-sm font-medium text-muted-foreground">
                기술 근거 보기 (리뷰어 {c.findings.length}건 · 빌더 답 {c.answers.length}건)
              </summary>
              <div className="mt-2 grid grid-cols-2 gap-3 max-[900px]:grid-cols-1">
                <div className="flex flex-col gap-2">
                  <h3 className="font-medium">리뷰어가 본 것</h3>
                  {c.findings.map((f, i) => (
                    <p key={i} className="rounded-md bg-secondary/40 px-3 py-2 text-sm">
                      <span className="font-mono text-[13px]">[{f.severity}] {f.location}</span><br />{f.reason}
                      {f.evidence && <><br /><span className="text-muted-foreground">근거: {f.evidence}</span></>}
                    </p>
                  ))}
                </div>
                <div className="flex flex-col gap-2">
                  <h3 className="font-medium">빌더의 답</h3>
                  {c.answers.length ? c.answers.map((a, i) => (
                    <p key={i} className="rounded-md bg-secondary/40 px-3 py-2 text-sm">
                      <span className="font-mono text-[13px]">{a.round}회차 · {a.location}</span><br />{a.evidence}
                      <br /><span className="text-muted-foreground">고치면 깨지는 것: {a.breaks.join(', ')} · 고정 테스트 {a.test}</span>
                    </p>
                  )) : <p className="text-sm text-muted-foreground">답 없이 방식을 바꿨다.</p>}
                </div>
              </div>
            </details>
            {!arbitrating && opts.length >= 2 && (
              <fieldset className="flex flex-col gap-2">
                <legend className="text-sm font-medium">{c.area} 제품 방향 선택</legend>
                {opts.map((opt, idx) => (
                  <label key={idx} className="flex items-baseline gap-2 rounded-md border border-border/70 px-3 py-2">
                    <input type="radio" name={`choice-${c.key}`} checked={cur?.choice === idx}
                      onChange={() => set(c.key, { choice: idx })} />
                    <span className="flex flex-col gap-0.5">
                      <span className="font-medium">
                        {opt.label}{idx === 0 && <span className="ml-1.5 rounded bg-secondary px-1.5 py-0.5 text-xs">권장</span>}
                      </span>
                      <span className="text-sm text-muted-foreground">{opt.summary}</span>
                    </span>
                  </label>
                ))}
                <label className="flex items-baseline gap-2 rounded-md border border-border/70 px-3 py-2">
                  <input type="radio" name={`choice-${c.key}`} checked={cur?.choice === 'custom'}
                    onChange={() => set(c.key, { choice: 'custom' })} />
                  <span className="font-medium">직접 방향 지시</span>
                  <span className="text-sm text-muted-foreground">위 선택지 외의 제품 정책을 직접 적습니다</span>
                </label>
                <textarea aria-label={`${c.area} 메모`} rows={2} maxLength={2000} value={cur?.note ?? ''}
                  placeholder={cur?.choice === 'custom' ? '원하는 제품 방향을 적는다' : '덧붙일 조건 (없어도 된다)'}
                  onChange={(e) => set(c.key, { note: e.target.value })}
                  className="rounded-md border border-input bg-background px-2 py-1 text-foreground max-[560px]:text-base" />
              </fieldset>
            )}
            {!arbitrating && opts.length < 2 && (
              <details className="rounded-md border border-border/60 px-3 py-2">
                <summary className="cursor-pointer text-sm text-muted-foreground">
                  비상 수동 지시 (중재 에이전트 재실행 대신 직접 방향을 적을 때만 사용)
                </summary>
                <div className="mt-2 flex flex-col gap-2">
                  <textarea aria-label={`${c.area} 비상 지시`} rows={2} maxLength={2000} value={cur?.note ?? ''}
                    placeholder="직접 방향을 적으면 중재 에이전트 대신 이 지침으로 진행합니다"
                    onChange={(e) => set(c.key, { choice: 'custom', note: e.target.value })}
                    className="rounded-md border border-input bg-background px-2 py-1 text-foreground max-[560px]:text-base" />
                </div>
              </details>
            )}
          </article>
        )
      })}
      {!arbitrating && (
        <div className="flex flex-wrap items-center gap-2">
          {!hasPolicyChoices && (
            <Btn tone="wait" disabled={busy || !conflicts.length}
              onClick={() => void act(() => api.arbitrate(repo))}>자동 중재 다시 실행</Btn>
          )}
          {(hasPolicyChoices || ready) && (
            <Btn tone={hasPolicyChoices ? 'wait' : undefined} disabled={busy || !ready}
              onClick={() => void act(() => api.rule(repo, head, Object.fromEntries(conflicts.map((c) => [c.key, resolved(c)!]))))}>
              결정 보내기
            </Btn>
          )}
        </div>
      )}
    </div>
  )
}
