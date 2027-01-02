import { memo, useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { Reply } from '@/components/Agent'
import { Choices } from '@/components/Blocks'
import { Btn } from '@/components/Modal'
import { Split, Title } from '@/components/OneshotSpec'
import { OneshotEvalBoard } from '@/components/OneshotEvalBoard'
import { getSwitch, modeOf, type Switch, type TranslationMode } from '@/lib/api'
import { api, stageLabel, type Answered, type Critique, type Inflight, type ProposalCard, type Research, type Review, type Slice, type SpecView } from '@/lib/oneshot'
import { useTurnAnswer, useWork } from '@/lib/work'
import { cn } from '@/lib/utils'

/** A stage that runs on its own, followed while it runs (`DESIGN.md`, "Oneshot window"): what is running and for
 *  how long, the run's work turns as they stream in its worktree, and beside them the stage's record — its tries
 *  against the server's caps, each review and critique with its findings, and what the run has spent. A stopped
 *  run shows the same, under its reason and `[재개]`, so why it stopped is read off what happened. */
type Act = (fn: () => Promise<SpecView>) => Promise<boolean>

const sliceStatus = {
  queued: '대기', active: '진행 중', measure: '실측 중', review: '리뷰 중', merging: '머지 중',
  merged: '머지됨', paused: '수정 대기', stopped: '멈춤',
}

/** Keep the backend record visible through the screen stages. */
export function sliceProgress(view: SpecView, resume: ReactNode) {
  const o = view.oneshot
  if (!o.slices?.length) return null
  const merged = o.slices.filter(s => s.status === 'merged').length
  const auto = !!o.auto_merge && o.auto_merge.run === o.run
  const fixes = o.fixes?.filter(f => f.status !== 'merged')
  const row = (s: Slice) => s.superseded_by ? (
    <details className="text-muted-foreground">
      <summary className="cursor-pointer">{s.id} · {s.title} · {s.superseded_by}에서 이어받음</summary>
      {s.stopped && <p>이전 중단 기록 · {s.stopped.detail}</p>}
    </details>
  ) : (
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <span className="font-mono text-[12px]">{s.id}</span>
      <span className="min-w-0 flex-1 basis-40">{s.title}</span>
      <span className={cn('font-medium', s.stopped ? 'text-wait' : s.status === 'queued' || s.status === 'merged' ? 'text-muted-foreground' : 'text-progress')}>
        {s.status === 'review' && !auto && !!s.pr && s.review?.verdict === 'approve' ? '직접 머지 대기' : sliceStatus[s.status]}
      </span>
      {s.pr?.url && <a href={s.pr.url} target="_blank" rel="noreferrer" className="underline underline-offset-4">PR #{s.pr.number}</a>}
      {s.stopped && <>
        <span className="basis-full text-wait">{s.stopped.detail}</span>
        {!view.stopped && s.id === view.active_slice && resume}
      </>}
    </div>
  )
  return (
    <section aria-label="백엔드 조각" className="shrink-0 px-10 pt-4 text-[13px] wrap-anywhere max-[1500px]:px-7 max-[560px]:px-4">
      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
        <h3 className="font-semibold tabular-nums">백엔드 조각 {merged}/{o.slices.length}</h3>
        <span>{auto ? '리뷰 통과 후 자동 머지' : '직접 머지'}</span>
        <span>{o.screen ? '화면 작업 열림' : merged === o.slices.length ? '화면 작업 준비 중' : '백엔드 전체 머지 후 화면 작업 시작'}</span>
      </div>
      {o.rescue?.pr1_close_error && <p role="status" className="mt-2 text-destructive">{o.rescue.pr1_close_error}</p>}
      <ol className="mt-2 flex max-h-56 flex-col gap-1 overflow-y-auto rounded-md border border-border bg-card px-4 py-3">
        {o.slices.map(s => <li key={s.id}>
          {row(s)}
          {fixes?.filter(f => f.resume_slice === s.id).map(f =>
            <div key={f.id} role="group" aria-label={`${f.slice} 수정 후 ${s.id} 재개`}
              className="mt-1 border-l-2 border-progress pl-3">{row(f)}</div>)}
        </li>)}
      </ol>
    </section>
  )
}

export function Track({ view, halt, post, apply, act, busy = false }: {
  act?: Act; busy?: boolean
  view: SpecView; halt?: ReactNode; post?: (text: string, asked?: Answered[], turn?: string, defect?: boolean) => Promise<boolean>
  apply?: () => Promise<boolean>
}) {
  const o = view.oneshot
  const decisionBlocked = view.stop_policy ? view.stop_policy.decision_required : HARD.includes(view.stopped?.reason ?? '')
  const canTell = TELLS.includes(view.stage) && !decisionBlocked
  const send = useCallback((text: string, asked?: Answered[], turn?: string) => {
    if (post) void post(text, asked, turn)
    else void api.tell(view.repo, text, asked, turn)
  }, [post, view.repo])
  const [sending, setSending] = useState(false)
  const [fault, setFault] = useState('')
  const answer = async (text: string, asked?: Answered[]) => {
    setSending(true); setFault('')
    try {
      await (post ?? ((t: string, a?: Answered[], n?: string) => api.tell(view.repo, t, a, n).then(() => true)))(
        text, asked, view.stopped?.review_key ?? '')
    } catch (err) {
      setFault(String(err instanceof Error ? err.message : err))
    } finally {
      setSending(false)
    }
  }
  const kinds = o.intent?.kinds ?? (o.intent?.kind ? [o.intent.kind] : [])   // a record from before kinds has one
  return (
    <Split label={`${stageLabel(view.stage, kinds)} 진행`} sideLabel="기록" side={<Record view={view} />}>
      <div className="flex flex-col gap-5 px-10 pt-5 pb-8 max-[1500px]:px-7 max-[560px]:px-4">
        {halt}
        {view.working !== 'measure' && ['tests', 'build', 'measure', 'review'].includes(view.stage) && <OneshotEvalBoard view={view} act={act} busy={busy} />}
        {view.stopped?.reason === 'design_input' && view.stopped.choices && <Choices
          key={view.stopped.review_key ?? view.stopped.detail} value={view.stopped.choices} korean={false}
          busy={sending || !!o.tell_pending?.length || !!view.working || !canTell} onSay={answer} />}
        {fault && <p role="alert" className="text-destructive">{fault}</p>}
        {view.proposal && act && (view.proposal.card && view.proposal.scope !== 'maintenance' && !view.proposal.pin_conflict
          ? <Direction key={view.proposal.card.card_id} repo={view.repo} card={view.proposal.card} act={act} busy={busy} />
          : <Proposal key={view.repo + view.proposal.ts} repo={view.repo} proposal={view.proposal} act={act} busy={busy} />)}
        {!!view.auto_co_evolutions?.length && <details className="text-sm text-muted-foreground">
          <summary className="cursor-pointer">자동 기술 교정 {view.auto_co_evolutions.length}건 · {view.auto_co_evolutions[0].targets.join(', ')} · 승인 기준 유지 확인</summary>
          <ul className="mt-2 space-y-2">{view.auto_co_evolutions.map(entry =>
            <li key={entry.ts} className="break-words">{entry.targets.join(', ')} · {entry.summary}</li>)}</ul>
        </details>}
        {view.stopped && canTell && !!o.defects_pending?.length &&
          (['build', 'build-front', 'review'].includes(view.stage) || (view.stage === 'measure' && o.fix)) &&
          <p role="status">결함 보고를 저장했습니다. [재개]를 누르면 다음 빌드에서 처리합니다.</p>}
        {o.inflight && <Now repo={view.repo} inflight={o.inflight} kinds={kinds} />}
        {/* As the box sends, so the pane follows the answer; with its questions, since the design model never saw them. */}
        <Log path={view.worktree ?? ''} active={!!o.inflight} asking={view.stopped?.reason === 'asked' ? view.stopped.turn : undefined}
          onSend={canTell ? send : undefined} />
        {canTell ? <Tell view={view} post={post} apply={apply} /> : (
          TELLS.includes(view.stage) && decisionBlocked && view.stop_policy?.notice && (
            <p role="status" className="rounded-md border border-border bg-card px-4 py-3 text-[13px] text-muted-foreground">
              {view.stop_policy.notice}
            </p>
          )
        )}
      </div>
    </Split>
  )
}

// The stages the owner can speak to the build agent in (`oneshot_tell.OPEN`), and those whose words wait for the
// frontend build (`WAIT`): the screens are being designed with them then.
export const TELLS = ['tests', 'build', 'measure', 'review', 'conflict', 'split', 'board', 'frontend', 'r2',
  'build-front', 'critique', 'phone', 'pc', 'r3']
const WAITS = ['split', 'board', 'frontend', 'r2']
const PARKED = ['measure', 'conflict', 'phone', 'pc', 'r3']
const FRONT = ['build-front', 'critique', 'phone', 'pc', 'r3', 'pr', 'done']
const HARD = ['kind', 'rekind', 'fake', 'maintenance', 'result_kept', 'budget', 'confirm_requirements', 'proposal_decision']

/** The owner's words to the build agent, any time it builds: said into the turn that runs, and the design rewritten
 *  from them before the next step, which carries on from the code as it is. `post` sends them; an idle screen
 *  passes its own, so the view the server answers with shows the rewrite starting at once; it resolves false when
 *  the server refused, and the words stay in the box. */
export function Tell({ view, post, apply }: {
  view: SpecView; post?: (text: string, asked?: Answered[], turn?: string, defect?: boolean) => Promise<boolean>
  apply?: () => Promise<boolean>
}) {
  const o = view.oneshot
  const [text, setText] = useState('')
  // What the owner sees while it runs is mostly a fault, not a design; a deep search is asked when loops keep failing.
  const [selected, setKind] = useState<'defect' | 'design' | 'research'>('defect')
  const needsInput = view.stopped?.reason === 'design_input'
  const kind = needsInput ? 'design' : selected
  const defect = kind === 'defect'
  const [busy, setBusy] = useState(false)
  const [fault, setFault] = useState('')
  const run = (fn: () => Promise<boolean>, done = () => {}) => {
    setBusy(true)
    setFault('')
    fn().then((taken) => { if (taken) done() })
      .catch((err) => setFault(String(err?.message ?? err))).finally(() => setBusy(false))
  }
  const send = () => text.trim() && run(() => kind === 'research'
    ? api.research(view.repo, text.trim()).then(() => true)
    : (post ?? ((t: string, _a?: Answered[], _n?: string, d?: boolean) =>
      api.tell(view.repo, t, undefined, undefined, d).then(() => true)))(text.trim(), undefined, undefined, defect),
  () => setText(''))
  const [older, setOlder] = useState(false)
  const history = [...(o.retold ?? [])].sort((a,b) => b.ts - a.ts)
  const waiting = o.tell_pending?.length ?? 0
  const faults = o.defects_pending?.length ?? 0
  // A parked run (`oneshot_tell.parked`) takes waiting words in only when the owner says so, and only words a
  // rewrite would take now (`oneshot_tell.taken`): those said while the screens are designed wait for their build.
  const parked = !view.working && (view.stopped ? !HARD.includes(view.stopped.reason) : PARKED.includes(view.stage))
  const due = (o.tell_pending ?? []).some((w) => !WAITS.includes(w.stage) || FRONT.includes(view.stage))
  return (
    <section aria-label="구현 에이전트에게 말하기" className="flex flex-col gap-2 rounded-lg border border-border bg-card px-4 py-3">
      <Title><span>구현 에이전트에게 말하기</span></Title>
      {!needsInput && <div role="radiogroup" aria-label="말의 종류" className="flex flex-wrap gap-4">
        <label className="flex items-center gap-1.5"><input type="radio" checked={defect} disabled={busy}
          onChange={() => setKind('defect')} />결함 보고</label>
        <label className="flex items-center gap-1.5"><input type="radio" checked={kind === 'design'} disabled={busy}
          onChange={() => setKind('design')} />설계 변경</label>
        <label className="flex items-center gap-1.5"><input type="radio" checked={kind === 'research'} disabled={busy}
          onChange={() => setKind('research')} />딥서칭 요청</label>
      </div>}
      <p className="text-muted-foreground">
        {needsInput ? (view.stopped?.choices ? '위 선택지에서 골라 답하거나, 아래에 직접 적어 보내면 설계 검토를 이어갑니다.'
          : '위에서 요청한 입력이나 변경 조건을 보내면 설계 검토를 이어갑니다.') : kind === 'research'
          ? '루프를 여러 번 돌아도 안 풀리는 문제를 바깥에서 찾게 한다. 서버가 지금까지의 말·시도·피드백을 문제별로 정리하고, 조사 모델이 다른 사람들의 실제 저장소를 찾고, 비판 모델이 이미 해 본 것이나 공식 문서 수준의 답을 되돌린다. 되돌릴 것이 없거나 4회가 되면 멈추고, 답은 [설계에 넣기]를 눌러야 설계에 들어간다.'
          : defect
          ? '프로그램을 써 보고 본 문제다. 설계 모델을 거치지 않는다. 빌드 에이전트가 도는 빌드 턴에 바로 들어가고, 실측에서 쉬고 있으면 고치는 빌드 턴이 바로 시작된다. 그 밖에는 다음 빌드 턴에 전달된다.'
          : WAITS.includes(view.stage)
            ? '화면을 정하는 중이라, 적은 말은 프런트엔드 빌드가 시작될 때 설계에 반영된다.'
            : '요구나 구성, 모델을 바꾸는 말이다. 도는 작업 턴에 바로 들어가고, 다음 단계 전에 설계 모델이 이 말이 바꾸는 항목만 고친다. 처음부터 다시 하지 않고 지금 코드에서 이어 간다.'}
      </p>
      <textarea value={text} onChange={(e) => setText(e.target.value)} rows={3} maxLength={4000} disabled={busy}
        aria-label="구현 에이전트에게 할 말" className="w-full resize-y rounded-md border border-border bg-background px-3 py-2" />
      <div className="flex flex-wrap items-center gap-3">
        <Btn disabled={busy || !text.trim()} onClick={send}>보내기</Btn>
        {waiting > 0 && <span className="text-[12.5px] text-muted-foreground">설계에 반영을 기다리는 말 {waiting}개</span>}
        {/* Words sent before the kinds were told apart; an answer to a question stays for the design. */}
        {view.working !== 'retell' && (o.tell_pending ?? []).some((w) => w.answers === undefined && !w.review_key) && (
          <Btn disabled={busy} onClick={() => run(() => api.defectsTell(view.repo).then(() => true))}>결함 보고로 돌리기</Btn>
        )}
        {faults > 0 && <span className="text-[12.5px] text-muted-foreground">다음 빌드 턴을 기다리는 결함 보고 {faults}개</span>}
        {due && parked && (
          <Btn disabled={busy} onClick={() => run(apply ?? (() => api.applyTell(view.repo).then(() => true)))}>지금 반영</Btn>
        )}
        {fault && <span role="alert" className="text-destructive">{fault}</span>}
      </div>
      {o.research && <ResearchView repo={view.repo} r={o.research} busy={busy} run={run} />}
      {o.auto_research && <ResearchView repo={view.repo} r={o.auto_research} busy={busy} run={run} auto />}
      {!!history.length && <section className="applied-history" aria-label="반영 기록">
        <strong>반영 기록 · {history.length}</strong>
        {history.slice(0, older ? history.length : 3).map((r,i) => {
          const result = r.review_key ? (r.changed.length || r.plan ? '설계 재검토' : '추가 입력 요청')
            : r.changed.length ? '설계 변경' : '설계 유지 · 빌드 전달'
          const words = r.words.join(' / ')
          return <details key={r.ts + ':' + i}>
            <summary>{result} · {r.changed.length}개 <span>{words || r.plan}</span></summary>
            <p>{words}</p>
            {r.plan && <p>{r.plan}</p>}
            <code>{[r.review_key, ...r.changed].filter(Boolean).join(' · ')}</code>
          </details>
        })}
        {history.length > 3 && <Btn aria-expanded={older} onClick={() => setOlder(!older)}>{older ? '접기' : '이전 기록 더 보기'}</Btn>}
      </section>}
    </section>
  )
}

// The roles `inflight` names that are not a stage of their own.
const ROLE_LABEL: Record<string, string> = { author: '설계 충돌 검토', critic: '화면 비평', talk: '요구 대화', intake: '하고 싶은 것', profile: '환경 카드' }
const roleLabel = (role: string, kinds: readonly string[]) => ROLE_LABEL[role] ?? stageLabel(role, kinds)

function clock(s: number) {
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), r = Math.floor(s % 60)
  return h ? `${h}시간 ${m}분` : m ? `${m}분 ${r}초` : `${r}초`
}

/** Seconds since `from` (ms), ticking. */
function useSince(from: number) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(id)
  }, [])
  return Math.max(0, (now - from) / 1000)
}

function Direction({ repo, card, busy, act }: { repo: string; card: ProposalCard; busy: boolean; act: Act }) {
  const [selected, select] = useState('')
  const [note, setNote] = useState('')
  const custom = selected === 'custom'
  return (
    <section aria-label="제품 방향 선택" className="flex min-w-0 flex-col gap-4 rounded-lg border border-wait/40 bg-card p-5">
      <div className="space-y-2">
        <h2 className="font-heading text-base font-semibold">{card.title}</h2>
        <p>{card.problem_plain}</p>
        <p className="inline-block rounded-md bg-secondary px-2.5 py-1 text-sm">{card.evidence_plain}</p>
        {card.plain_status === 'polishing' && <p role="status" className="text-sm text-muted-foreground">설명을 다듬고 있습니다.</p>}
      </div>
      <fieldset disabled={busy} className="flex min-w-0 flex-col gap-2">
        <legend className="sr-only">다음 작업 방향</legend>
        {card.options.map(item => (
          <label key={item.id} className={cn('flex cursor-pointer items-start gap-3 rounded-md border p-3',
            selected === item.id ? 'border-wait bg-wait/5' : 'border-border')}>
            <input className="mt-1" type="radio" name="direction" value={item.id} checked={selected === item.id}
              onChange={() => select(item.id)} />
            <span className="flex min-w-0 flex-col gap-1 break-words">
              <span className="font-semibold">{item.label}
                {item.recommended && <span className="ml-2 rounded bg-wait/10 px-1.5 py-0.5 text-xs">추천</span>}</span>
              <span>{item.summary}</span>
              <span className="text-sm text-muted-foreground">{item.tradeoff}</span>
            </span>
          </label>
        ))}
        <label className="flex cursor-pointer items-center gap-3 px-3 py-2">
          <input type="radio" name="direction" value="custom" checked={custom} onChange={() => select('custom')} />
          직접 방향 적기
        </label>
        {custom && <textarea aria-label="원하는 방향" rows={4} required maxLength={4000} value={note}
          onChange={e => setNote(e.target.value)} placeholder="어떤 결과를 원하시나요?"
          className="w-full resize-y rounded-md border border-border bg-background p-3" />}
      </fieldset>
      <div><Btn tone="wait" disabled={busy || !selected || (custom && !note.trim())}
        onClick={() => void act(() => api.proposalDecide(repo, card, selected, custom ? note.trim() : ''))}>
        선택한 방향으로 진행
      </Btn></div>
      <details className="text-sm text-muted-foreground">
        <summary className="cursor-pointer">기술 근거 및 원문 보기</summary>
        <pre className="mt-2 max-h-80 overflow-auto whitespace-pre-wrap break-all">{JSON.stringify(card.technical_details, null, 2)}</pre>
      </details>
    </section>
  )
}

/** A higher model's design change the run stopped on: `[재개]` alone resends the same build turn, so the owner
 *  reads it here and `[제안 적용]` sends it as a design word that also reaches the contract tests. */
function Proposal({ repo, proposal, act, busy }: { repo: string; proposal: NonNullable<SpecView['proposal']>; act: Act; busy: boolean }) {
  const [draft, setDraft] = useState<string | null>(null)
  const text = draft ?? proposal.text
  const length = Array.from(text.trim()).length
  const limit = proposal.limit ?? 12000 // Older servers enforced this limit without advertising it.
  const [fault, setFault] = useState('')
  const editing = proposal.editing
  const destination = proposal.scope === 'maintenance' || text.trim() === proposal.text
    ? (proposal.scope ?? (proposal.fixtures_only ? 'fixtures' : 'design')) : 'design'
  const disabled = busy || !length || length > limit
  const submit = (mode?: 'maintenance' | 'build') => {
    setFault('')
    void act(() => api.proposalApply(repo, proposal.ts, text.trim(), mode))
  }
  const route = ({
    maintenance: ['유지보수 또는 환경 확인이 필요합니다', proposal.requires_update
      ? '유지보수 대기로 기록한 뒤 서버 변경을 적용하고 재개하세요.'
      : proposal.kind === 'server' ? '서버 변경이 필요하다고 보고됐습니다. 업데이트 없이 재개하면 같은 문제가 반복될 수 있습니다.'
        : '유지보수 앱에서 확인할 수 있도록 기록하거나, 환경 조치를 마쳤다면 현재 단계를 재개하세요.'],
    plan: ['프로젝트 실측 계획 수정', '적용하면 빌드 단계에서 실측 계획과 출력을 고칩니다.'],
    timing: ['계약 검사 실행 시점 변경', '표시된 검사를 해당 에피소드의 실측 뒤에 실행합니다.'],
    fixtures: ['상위 모델이 계약 테스트 수정을 제안했다', '승인된 설계를 기준으로 테스트 데이터를 고칩니다.'],
  } as Record<string, string[]>)[destination] ?? ['상위 모델이 설계를 바꾸자고 제안했다', '적용하면 설계를 갱신하고 계약 테스트부터 고칩니다.']
  const { ts } = proposal
  const shorten = useCallback((retry = false) => {
    setFault('')
    api.proposalShorten(repo, ts, retry).then(() => window.dispatchEvent(new Event('spec-changed')))
      .catch((err) => setFault(String(err)))
  }, [repo, ts])
  useEffect(() => {
    if (editing === 'needed') shorten()
  }, [editing, shorten])
  return (
    <section aria-label={proposal.pin_conflict ? "고정 계약 테스트 검토" : "상위 모델의 제안"} className="flex flex-col gap-2 rounded-lg border border-wait/40 bg-card px-4 py-3">
      <p className="font-heading text-[15px] font-semibold">
        {proposal.pin_conflict ? '서버가 고정된 계약 파일의 변경을 발견했습니다' : route[0]}</p>
      <p className="text-muted-foreground">
        {proposal.pin_conflict ? '적용하면 계약 테스트 단계에서 아래 파일의 차이를 검토하고 승인된 설계에 맞게 검증합니다.' :
          <>구현 에이전트가 막힌 이유: {proposal.condition || '보고에 적혀 있지 않다'}. {route[1]}</>}
      </p>
      {proposal.pin_details && <details><summary>검토할 전체 파일과 내용 해시</summary>
        <pre className="max-h-80 overflow-auto whitespace-pre-wrap">{proposal.pin_details}</pre></details>}
      {(editing === 'needed' || editing === 'running') && <p role="status">설계 모델이 제안을 줄이고 원문과 대조하고 있습니다.</p>}
      {editing === 'failed' && <p role="alert">원문을 유지했습니다. {proposal.edit_error}</p>}
      {(editing === 'failed' || (editing === 'needed' && fault)) &&
        <Btn onClick={() => shorten(true)}>설계 모델에 다시 요청</Btn>}
      {editing === 'ready' && <details><summary>설계 모델 수정 전 원문 보기</summary>
        <pre className="max-h-80 overflow-auto whitespace-pre-wrap">{proposal.original}</pre></details>}
      {editing === 'ready' && draft !== null && <Btn onClick={() => setDraft(null)}>설계 모델 수정본 보기</Btn>}
      <textarea aria-label={proposal.pin_conflict ? '검토할 계약 파일' : '적용할 설계 변경'} rows={8} value={text} disabled={busy} readOnly={proposal.pin_conflict}
        className="w-full resize-y rounded border border-border bg-background p-2" onChange={e => setDraft(e.target.value)} />
      <span aria-live="polite">{length} / {limit}자{length > limit && draft !== null && " · 적용할 변경만 남겨 주세요"}</span>
      <span className="flex flex-wrap gap-2">
        {destination === 'maintenance' ? <>
          <Btn disabled={disabled} onClick={() => submit('maintenance')}>유지보수 대기로 기록</Btn>
          {!proposal.requires_update && <Btn disabled={disabled} onClick={() => submit('build')}>
            {proposal.kind === 'server' ? '서버 업데이트 없이 강제 재개' : '환경 확인됨 · 바로 재개'}</Btn>}
        </> : <Btn disabled={disabled} onClick={() => submit()}>제안 적용</Btn>}
      </span>
      {fault && <p role="alert" className="text-[12.5px] text-destructive">{fault}</p>}
    </section>
  )
}

const STRATEGY = {
  reuse: '기존 구현 활용', boundary: '입출력 경계 점검', simplify: '중복 제거', alternative: '다른 접근법 탐색',
}
const VERDICT = { accepted: '단계 통과', rejected: '미통과', interrupted: '중단', pending: '판정 대기', blocked: '평가 전 중단' }

/** What runs now. A work turn streams below; a model call answers once, into the record beside. */
function Now({ repo, inflight, kinds }: { repo: string; inflight: Inflight; kinds: readonly string[] }) {
  const s = useSince(inflight.sent * 1000)
  const still = useSince((inflight.moved ?? inflight.sent) * 1000)
  const work = !!inflight.turn
  const trial = inflight.experiment
  const [stopping, setStopping] = useState(false)
  const [fault, setFault] = useState('')
  return (
    <section aria-label="지금" className="flex flex-col gap-1 rounded-lg border border-border bg-card px-4 py-3">
      <p className="flex flex-wrap items-center gap-x-2 font-heading text-[15px] font-semibold">
        <span aria-hidden className="size-2 shrink-0 rounded-full bg-progress motion-safe:animate-pulse" />
        {roleLabel(inflight.role, kinds)} {work ? '작업 턴' : '모델 호출'}
        <span role="timer" className="font-mono text-[13px] font-normal tabular-nums text-muted-foreground">{clock(s)}째</span>
        <span className="text-[12px] font-normal text-faint">
          {inflight.model || '기본 모델'}{inflight.effort ? ` · ${inflight.effort}` : ''}
        </span>
        {work && (
          // The turn ends where it stands; the stage stops for `[재개]`, which first takes in any word waiting.
          <span className="ml-auto">
            <Btn disabled={stopping} onClick={() => {
              setStopping(true); setFault('')
              api.stop(repo, inflight.turn ?? '').catch((err) => setFault(String(err))).finally(() => setStopping(false))
            }}>멈춤</Btn>
          </span>
        )}
      </p>
      {fault && <p role="alert" className="text-[12.5px] text-destructive">{fault}</p>}
      {trial && <p className="text-[13px] leading-relaxed [overflow-wrap:anywhere]">
        RRSI {trial.round}회차 · {STRATEGY[trial.method]}{trial.explore && ' · 접근법 전환'}
        {trial.targets.length > 0 && <> · {trial.targets.join(', ')}</>}
        {trial.incumbent && <> · 비교 기준 <code>{trial.incumbent.slice(0, 10)}</code></>}
      </p>}
      <p className="text-muted-foreground">
        {work ? '에이전트가 작업트리에서 하는 일이 아래 작업 기록에 그대로 흐른다.'
          : '답이 한 번에 온다. 오면 그 결과가 기록에 남고 다음 단계가 열린다.'}
      </p>
      {!work && (
        // What the model does meanwhile, from its own events (`oneshot.ask`), written every heartbeat.
        // Only the status is announced; the ticking age beside it is not.
        <p className="text-[12.5px] text-muted-foreground">
          <span aria-live="polite">
            {inflight.waiting && `${inflight.waiting} · `}
            {!inflight.waiting && inflight.doing && <span className="font-mono">{inflight.doing}</span>}
            {!inflight.waiting && inflight.doing && ' · '}
            {inflight.wrote ? `답 ${inflight.wrote.toLocaleString()}자 · ` : ''}
            {inflight.moved ? '' : '아직 모델의 첫 움직임이 없다 · '}
          </span>
          {inflight.moved ? `마지막 움직임 ${clock(still)} 전` : `${clock(still)}째`}
        </p>
      )}
    </section>
  )
}

const SHOWN = 6   // turns kept open; earlier ones fold behind one button
const NOOP_PEEK = () => {}

/** The run's worktree turns, live: the same record and stream maintenance shows for a task, read-only here. */
// `asking`: the turn a run stopped on its question waits on; only its form answers, whatever turn came after.
const Log = memo(function Log({ path, active, asking, onSend }: {
  path: string; active: boolean; asking?: string; onSend?: (text: string, asked?: Answered[], turn?: string) => void
}) {
  // Its own record: a turn the server starts here (each attempt, a review's repair) reaches it on the feed.
  const work = useWork()
  const { load, forget } = work
  const onAnswer = useTurnAnswer(path, work.answer)
  const send = useCallback((text: string, asked?: Answered[]) => onSend?.(text, asked, asking), [onSend, asking])
  const [mode, setMode] = useState<TranslationMode>('off')
  const [all, setAll] = useState(false)
  const [failed, setFailed] = useState('')   // the path whose record could not be read
  const end = useRef<HTMLDivElement>(null)
  // The agent's answers come in English: shown in Korean as maintenance shows them, by the same switch, read
  // again whenever it is set here (`setSwitch`) or anywhere else (the feed's `sync` resyncs every window).
  useEffect(() => {
    const set = (event: Event) => setMode(modeOf((event as CustomEvent<Switch>).detail))
    const read = () => { getSwitch().then((s) => setMode(modeOf(s))).catch(() => {}) }
    read()
    window.addEventListener('switch', set)
    window.addEventListener('server-resync', read)
    return () => {
      window.removeEventListener('switch', set)
      window.removeEventListener('server-resync', read)
    }
  }, [])
  // Leaving the run closes its stream: each turn awaiting an answer would otherwise keep a connection open.
  const read = useCallback(() => { load(path).then((ok) => setFailed(ok ? '' : path)) }, [path, load])
  useEffect(() => {
    if (!path) return
    read()
    return () => forget(path)
  }, [path, read, forget])
  const turns = (path && work.turns[path]) || []
  const last = turns.at(-1)
  const grown = turns.length + (last?.text.length ?? 0) + (last?.steps.length ?? 0)
  const nextScroll = useRef(0)
  useEffect(() => {
    if (!last?.pending) return
    const timer = window.setTimeout(() => {
      nextScroll.current = performance.now() + 250
      end.current?.scrollIntoView({ block: 'end' })
    }, Math.max(0, nextScroll.current - performance.now()))
    return () => window.clearTimeout(timer)
  }, [grown, last?.pending])
  const shown = all ? turns : turns.slice(-SHOWN)

  return (
    <section aria-label="작업 기록" className="flex flex-col gap-3">
      <Title><span>작업 기록</span>{turns.length > 0 && <span className="font-mono">턴 {turns.length}개</span>}</Title>
      {path && failed === path && !turns.length && (
        <p role="alert" className="flex flex-wrap items-center gap-3 text-destructive">
          작업 기록을 읽지 못했다.<Btn tone="ghost" onClick={read}>다시 읽기</Btn>
        </p>
      )}
      {(!path || failed !== path) && !turns.length && (
        <p className="text-muted-foreground">
          {active ? '모델이 작업 중입니다. 진행 상황은 위에서 볼 수 있습니다.' : '아직 이 작업트리에 기록된 작업이 없습니다.'}
        </p>
      )}
      {turns.length > shown.length && (
        <Btn tone="ghost" className="self-start" onClick={() => setAll(true)}>앞선 턴 {turns.length - shown.length}개 보기</Btn>
      )}
      {shown.map((t) => t.role === 'user' ? (
        <details key={t.key} className="rounded-md border border-border px-3 py-2">
          <summary className="cursor-pointer text-[12.5px] text-muted-foreground">서버가 보낸 지시</summary>
          <pre className="mt-2 max-h-72 overflow-auto whitespace-pre-wrap break-words font-mono text-[12px] text-faint">{t.text}</pre>
        </details>
      ) : (
        <div key={t.key} className="rounded-md border border-border bg-card px-3 py-2.5">
          <Reply turn={t} on={mode !== 'off'} progressOn={mode === 'full'} onPeek={NOOP_PEEK}
            // a choice the build agent offered goes back as the owner's words; streamed or read back from the record
            onSend={onSend && asking && (t.turn ?? t.record) === asking   // only the question the run waits on
              ? send : undefined}
            onAnswer={onAnswer} />
        </div>
      ))}
      <div ref={end} />
    </section>
  )
})

const ATTEMPTED = new Set(['tests', 'build', 'build-front', 'pr'])   // the stages the server's check retries

function money(v?: number) { return v == null ? '' : `$${v.toFixed(2)}` }

/** The stage's record: its tries against the caps, every review and critique, and the spend so far. */
function Record({ view }: { view: SpecView }) {
  const o = view.oneshot
  const lim = view.limits
  const spent = o.spend ?? {}
  const usage = Object.entries(spent.usage ?? {})
  const reported = usage.reduce((n, [, row]) => n + (row.reported ?? 0), 0)
  const of = (n: number, cap?: number) => `${n}${cap ? ` / ${cap}` : ''}`
  // A running check is on its next try; a stopped one counts the checks that failed, as the server does.
  const tried: [string, string] = view.working
    ? ['시도', of((o.attempts ?? 0) + 1, lim?.attempts)] : ['검사 실패', of(o.attempts ?? 0, lim?.attempts)]
  // Only the critiques since the count restarted go against the cap; a cap stop restarts it at once, and keeps
  // the count it reached (`counted`) — a failed critique call stops for the same reason with none.
  // Several kinds count each kind's own, the kind of the last critique (`oneshot_critique.counted`).
  const looks = o.critiques?.length ?? 0
  const last = o.critiques?.at(-1)?.kind
  const base = Math.max(o.critique_base ?? 0, last ? o.critique_bases?.[last] ?? 0 : 0)
  const since = (o.critiques ?? []).slice(base).filter((c) => c.kind === last).length
  // A cap stop saved before `counted` says the count only in its detail, which the server words the same way.
  const before = view.stopped?.reason === 'critique' && /^(\d+)회차에도 높은 발견/.exec(view.stopped.detail)
  const reached = view.stopped?.counted ?? (before ? Number(before[1]) : 0)
  const counted = since === 0 && reached ? reached : since
  const facts: [string, string][] = [
    ...(ATTEMPTED.has(view.stage) ? [tried] : []),
    ...(o.reviews?.length ? [['리뷰 거절', of(o.refused ?? 0, lim?.refusals)] as [string, string]] : []),
    ...(looks ? [['화면 비평', of(counted, lim?.critiques) + (counted !== looks ? ` · 모두 ${looks}회` : '')] as [string, string]] : []),
    ...(o.cases?.length ? [['계약 테스트', `${o.cases.length}개`] as [string, string]] : []),
    // Beside the spending, the gate runs that reached each outside call (`oneshot_calls.reached`).
    ...(o.design?.outside?.length
      ? [['바깥 호출', o.design.outside.map((x) => `${x.id} ${o.calls?.[x.id] ?? 0}번`).join(' · ')] as [string, string]] : []),
    ['쓴 것', [spent.measured_usd != null ? `에이전트 API (평가 턴 포함) ${money(spent.measured_usd)}` : !spent.unknown && money(spent.usd),
      !!spent.estimated_usd && `추정 ${money(spent.estimated_usd)}`,
      !!spent.subscription_calls && `구독 ${spent.subscription_calls}턴`, !!spent.unknown && `미보고 ${spent.unknown}턴`,
      (spent.legacy_usd || (spent.unknown && spent.measured_usd == null)) && '이전 비용 구분 불가',
      spent.seconds != null && clock(spent.seconds), spent.calls != null && `호출 ${spent.calls}번`]
      .filter(Boolean).join(' · ') || '아직 없다'],
  ]
  return (
    <>
      <Title><span>기록</span></Title>
      <dl className="grid grid-cols-[6.5rem_minmax(0,1fr)] gap-x-4 gap-y-2">
        {facts.map(([k, v]) => [
          <dt key={`${k}-t`} className="text-muted-foreground">{k}</dt>,
          <dd key={`${k}-d`} className="font-mono tabular-nums">{v}</dd>,
        ])}
      </dl>
      {!!o.rrsi?.history.length && <details className="mt-4 text-[13px]">
        <summary className="cursor-pointer">RRSI 실험 {o.rrsi.history.length}건 · {o.rrsi.selected
          ? `채택 ${o.rrsi.selected.slice(0, 10)}` : '최종 채택 전'}</summary>
        {o.rrsi.history.slice().reverse().map((t) => <div key={t.ts} className="border-t border-border py-2 tabular-nums [overflow-wrap:anywhere]">
          <p><strong>{roleLabel(t.stage, o.intent?.kinds ?? [])} {t.round}회차</strong> · {STRATEGY[t.method]}</p>
          <p>{t.head && <code>{t.head.slice(0, 10)} · </code>}{VERDICT[t.verdict]} · {clock(t.seconds)} · {t.tokens == null
            ? '토큰 미보고' : `${t.tokens.toLocaleString()} 토큰${t.partial ? ' 이상 (부분 집계)' : ''}`}</p>
          {!!t.checks?.count && <p>{t.checks.suite === 'review' ? '리뷰 검사' : '전체 검사'} {t.checks.count}건
            · 실패 {t.checks.red?.length ?? 0}건 · 건너뜀 {t.checks.skipped ?? 0}건</p>}
          {t.probe && <p className="text-muted-foreground">독립 리뷰에서 검토한 반례 · {t.probe}</p>}
          {!!t.evaluation?.failed?.length && <p className="text-muted-foreground">실패 항목 {t.evaluation.failed.join(', ')}</p>}
        </div>)}
      </details>}
      {usage.length > 0 && <details className="mt-4 text-[13px]">
        <summary className="cursor-pointer">토큰과 도구 사용량 · 토큰 보고 {reported}/{spent.calls}턴</summary>
        <p className="my-2 text-muted-foreground">보고된 값만 합산합니다. 제공자에 따라 입력에 캐시가 포함됩니다. 검색은 도구에 직접 표시된 횟수입니다.</p>
        {usage.map(([role, u]) => <div key={role} className="border-t border-border py-2 tabular-nums">
          <strong>{roleLabel(role, o.intent?.kinds ?? [])}</strong> · {clock(u.seconds)} · 도구 {u.tools}회 · 검색 {u.searches}회
          <p>{u.reported ? `입력 ${u.input?.toLocaleString()} · 출력 ${u.output?.toLocaleString()} · 캐시 읽기 ${u.cached?.toLocaleString()}` : '토큰 미보고'} ({u.reported ?? 0}/{u.turns}턴{u.partial ? `, 부분 집계 ${u.partial}턴` : ''})</p>
        </div>)}
      </details>}
      {!!o.reviews?.length && <Reviews reviews={o.reviews} />}
      {!!o.critiques?.length && <Critiques critiques={o.critiques} />}
      <div className="pb-6" />
    </>
  )
}

// `wait` is only for what waits on the owner (`DESIGN.md`, "Color"): a finding is not, so the worst is `warn`
// and the rest step down in ink.
const SEVERE: Record<string, string> = {
  P0: 'bg-destructive/15 text-destructive', high: 'bg-destructive/15 text-destructive',
  P1: 'bg-secondary text-foreground', medium: 'bg-secondary text-foreground',
}
function Severity({ s }: { s: string }) {
  return <span className={cn('rounded px-1 font-mono text-[11px]', SEVERE[s] ?? 'bg-secondary text-muted-foreground')}>{s}</span>
}
const tally = (list: { severity: string }[]) =>
  Object.entries(list.reduce<Record<string, number>>((n, f) => ({ ...n, [f.severity]: (n[f.severity] ?? 0) + 1 }), {}))
    .map(([s, n]) => `${s} ${n}`).join(' · ')

const blocking = (r: Review) => r.findings.filter(f => f.severity !== 'P2' && !f.device)
const area = (f: { area?: string }) => (f.area ?? '').split(/\s+/).filter(Boolean).join(' ').toLowerCase()

/** Per round, in order: the blocking findings, the areas no earlier round named, and the diff's size. A count
 * that does not fall while the diff grows is the loop failing to converge. */
function trend(reviews: Review[]) {
  const seen = new Set<string>()
  return reviews.map(r => {
    const areas = new Set(blocking(r).map(area).filter(Boolean))
    const fresh = [...areas].filter(a => !seen.has(a)).length
    areas.forEach(a => seen.add(a))
    return { blocking: blocking(r).length, fresh, added: r.added, narrow: r.focus === 'narrow' }
  })
}

/** Every review, the latest first and open: its verdict, the HEAD it read and each finding, under the trend. */
function Reviews({ reviews }: { reviews: Review[] }) {
  const rounds = trend(reviews)
  return (
    <section aria-label="백엔드 리뷰" className="flex flex-col gap-2">
      <Title><span>백엔드 리뷰</span><span className="font-mono">{reviews.length}회</span></Title>
      {reviews.length > 1 && (
        <p aria-label="리뷰 추이" className="text-[12px] text-faint">
          막는 발견 <span className="font-mono">{rounds.map(t => t.blocking).join(' → ')}</span>
          {' '}· 새 영역 <span className="font-mono">{rounds.map(t => t.fresh).join(' → ')}</span>
          {rounds.some(t => t.added !== undefined) && <>
            {' '}· 추가 줄 <span className="font-mono">{rounds.map(t => t.added ?? '?').join(' → ')}</span></>}
        </p>
      )}
      {[...reviews].reverse().map((r, i) => (
        <details key={reviews.length - i} open={i === 0} className="rounded-md border border-border bg-background px-3 py-2">
          <summary className="cursor-pointer">
            <span className="font-medium">{reviews.length - i}회차</span>{' '}
            <span className={r.verdict === 'approve' ? 'text-muted-foreground' : 'text-destructive'}>{r.verdict === 'approve' ? '승인' : '거절'}</span>
            <span className="text-[12px] text-faint"> · <code>{r.head.slice(0, 8)}</code>{r.findings.length > 0 && ` · ${tally(r.findings)}`}
              {rounds[reviews.length - 1 - i].fresh > 0 && ` · 새 영역 ${rounds[reviews.length - 1 - i].fresh}`}
              {r.focus === 'narrow' && ' · 바뀐 줄 위주로 읽음'}</span>
          </summary>
          <ul className="mt-2 flex flex-col gap-2">
            {r.findings.map((f, j) => (
              <li key={j} className="flex flex-col gap-0.5">
                <span className="flex flex-wrap items-center gap-1.5"><Severity s={f.severity} /><code className="break-all text-[12px] text-muted-foreground">{f.location}</code></span>
                <span className="break-keep">{f.reason}</span>
                {f.repro && f.repro !== f.reason && <span className="whitespace-pre-wrap text-muted-foreground">재현 방법 · {f.repro}</span>}
              </li>
            ))}
          </ul>
        </details>
      ))}
    </section>
  )
}

/** Every look at the built screens, the latest first and open. */
function Critiques({ critiques }: { critiques: Critique[] }) {
  return (
    <section aria-label="화면 비평" className="flex flex-col gap-2">
      <Title><span>화면 비평</span><span className="font-mono">{critiques.length}회</span></Title>
      {[...critiques].reverse().map((c, i) => (
        <details key={critiques.length - i} open={i === 0} className="rounded-md border border-border bg-background px-3 py-2">
          <summary className="cursor-pointer">
            <span className="font-medium">{critiques.length - i}회차</span>{' '}
            <span className={c.clean ? 'text-muted-foreground' : 'text-destructive'}>{c.clean ? '높은 발견 없음' : '높은 발견 있음'}</span>
            {/* The shots it read: a clean look is read twice, so two critiques can share one. */}
            <span className="text-[12px] text-faint"> · 촬영 {c.look}{c.findings.length > 0 && ` · ${tally(c.findings)}`}</span>
          </summary>
          <ul className="mt-2 flex flex-col gap-2">
            {c.findings.map((f, j) => (
              <li key={j} className="flex flex-col gap-0.5">
                <span className="flex flex-wrap items-center gap-1.5"><Severity s={f.severity} />
                  <span className="text-[12px] text-muted-foreground">{f.route} · {f.viewport} · {f.state}</span></span>
                <span className="break-keep">{f.what}</span>
              </li>
            ))}
          </ul>
        </details>
      ))}
    </section>
  )
}

const RESEARCH_STATE: Record<Research['state'], string> = {
  dossier: '지금까지의 말·시도·피드백을 정리하는 중', research: '조사하는 중', rebut: '비판 모델이 검토하는 중',
  done: '끝남', failed: '실패', stopped: '멈춤', applied: '설계에 넣음',
}

/** The deep search's state, each round's critique folded under it, and the press that puts its answer into the design. */
function ResearchView({ repo, r, busy, run, auto = false }: {
  repo: string; r: Research; busy: boolean; run: (fn: () => Promise<boolean>) => void; auto?: boolean
}) {
  const [open, setOpen] = useState<{ ts: number; n: number; research: string; rebut: string } | null>(null)
  const at = (n: number) => open?.ts === r.ts && open.n === n   // a round of the research shown, never an older one
  const shown = (n: number) => at(n) ? setOpen(null)
    : api.researchRound(repo, n, r.ts, auto).then((t) => setOpen({ ts: r.ts, n, ...t }))
  const last = r.rounds[r.rounds.length - 1]
  return (
    <div aria-label={auto ? '자동 딥서칭' : '딥서칭'} className="flex flex-col gap-2 rounded-md border border-border px-3 py-2">
      <p className="font-medium">
        {auto ? '자동 딥서칭' : '딥서칭'} — {RESEARCH_STATE[r.state]}
        {r.rounds.length > 0 && ` · ${r.rounds.length}회차`}
        {r.state === 'done' && (r.converged ? ' · 되돌릴 것 없이 수렴' : ' · 4회까지 돌고도 비판이 남음')}
      </p>
      <p className="text-[12.5px] text-muted-foreground">요청: {r.direction}</p>
      {r.error && <p role="alert" className="text-destructive">{r.error}</p>}
      <ol className="flex flex-col gap-1 text-[12.5px]">
        {r.rounds.map((x) => (
          <li key={x.n}>
            <button type="button" className="underline" onClick={() => shown(x.n)}>{x.n}회차</button>
            {x.verdict && (x.verdict.converged ? ' — 비판: 되돌릴 것 없음' : ` — 비판: ${x.verdict.items.length}개 되돌림`)}
            {at(x.n) && open && (
              <div className="mt-1 flex flex-col gap-2">
                <pre className="max-h-96 overflow-auto whitespace-pre-wrap rounded bg-muted p-2">{open.research}</pre>
                {open.rebut && <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded bg-muted p-2">{open.rebut}</pre>}
              </div>
            )}
          </li>
        ))}
      </ol>
      {(r.state === 'done' || r.state === 'applied') && last && (
        <>
          <p className="text-[12.5px] text-muted-foreground">설계에 넣을 말</p>
          <pre className="whitespace-pre-wrap rounded bg-muted p-2 text-[12.5px]">{last.word}</pre>
        </>
      )}
      <div className="flex flex-wrap gap-3">
        {!auto && r.state === 'done' && (
          <Btn disabled={busy} onClick={() => run(() => api.researchApply(repo, r.ts).then(() => true))}>설계에 넣기</Btn>
        )}
        {(r.state === 'stopped' || r.state === 'failed') && (
          <Btn disabled={busy} onClick={() => run(() => api.researchResume(repo, auto).then(() => true))}>재개</Btn>
        )}
      </div>
    </div>
  )
}
