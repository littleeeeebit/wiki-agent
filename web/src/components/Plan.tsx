import { ChevronDown, Gauge, ListChecks, Minus, Plus, SlidersHorizontal, Users, X } from 'lucide-react'
import { useRef, useState } from 'react'
import { Btn } from '@/components/Modal'
import { Toolbar } from '@/components/Toolbar'
import { Questions } from '@/components/Questions'
import * as api from '@/lib/api'
import type { Options, PlanRole, Spec } from '@/lib/api'

const ROLES: { key: 'planner' | 'reviser' | 'reviewer'; label: string; note: string }[] = [
  { key: 'planner', label: '계획자', note: '조사하고 새 계획 폴더의 초안을 쓴다. 읽기 전용, 웹 검색만' },
  { key: 'reviser', label: '수정자', note: '리뷰 뒤 문서를 고친다. 서버가 계획 폴더 안에만 쓴다' },
  { key: 'reviewer', label: '리뷰어', note: '따로 연 읽기 전용 세션. 계획자와 같은 세션은 되지 않는다' },
]

const field = 'w-full rounded-md border border-input bg-background'

/** `[계획]`: a goal, three roles and the limits, all submitted before anything
 *  starts. The server makes the plan's worktree and spec and runs the planner;
 *  nothing is implemented or merged after the review allows it. */
type PlanProps = {
  repo: string
  active: boolean
  options: Options | null
  onClose: () => void
  onStarted: (spec: Spec) => void
}

export function PlanStart({ open, ...props }: PlanProps & { open: boolean }) {
  // A covered plan keeps its draft, but only the visible visit owns a response.
  // Pending requests also keep their keys across project switches.
  const [pending, setPending] = useState<string[]>([])
  const current = open && props.repo
  const owners = current && !pending.includes(current) ? [...pending, current] : pending
  return owners.map(repo => <PlanForm key={repo} {...props} repo={repo} active={props.active && repo === current}
    onPending={busy => setPending(list => busy ? [...list, repo] : list.filter(id => id !== repo))} />)
}

function PlanForm({ repo, active, options, onClose, onStarted, onPending }: PlanProps & {
  onPending: (busy: boolean) => void
}) {
  const form = useRef<HTMLElement>(null)
  // The server binds each request ID to one input revision, even after a late success.
  const requests = useRef(new Map<string, string>())
  const [goal, setGoal] = useState('')
  const [context, setContext] = useState('')
  const [slug, setSlug] = useState('')
  const [stages, setStages] = useState('')
  const [roles, setRoles] = useState<Record<string, PlanRole>>(
    { planner: { model: '', effort: '' }, reviser: { model: '', effort: '' }, reviewer: { model: '', effort: '' } })
  // No defaults: an unlimited or zero allowance never starts.
  const [minutes, setMinutes] = useState('')
  const [calls, setCalls] = useState('')
  const [tokens, setTokens] = useState('')
  const [working, setWorking] = useState(false)
  const [fault, setFault] = useState('')

  const limits = { seconds: Number(minutes) * 60, calls: Number(calls), tokens: Number(tokens) }
  const positive = Object.values(limits).every((v) => Number.isFinite(v) && v > 0)
  const ready = goal.trim() !== '' && positive && !working && Object.values(roles).every((role) => role.model)

  const submit = async () => {
    // A reopened form has the same request key but a new screen. Only the
    // screen that submitted may navigate, select a worktree or report an error.
    const screen = form.current
    if (!screen || !ready) return
    const ownsScreen = () => form.current === screen && screen.getClientRects().length > 0
    setFault('')
    setWorking(true)
    onPending(true)
    try {
      const input = {
        goal, context, slug, stages: stages ? Number(stages) : null,
        roles: { planner: roles.planner, reviser: roles.reviser, reviewer: roles.reviewer },
        limits: { ...limits, calls: Math.floor(limits.calls), tokens: Math.floor(limits.tokens) },
      }
      const revision = JSON.stringify(input)
      const key = requests.current.get(revision) ?? crypto.randomUUID()
      requests.current.set(revision, key)
      const spec = await api.startPlan({ ...input, request_id: key }, repo)
      if (ownsScreen()) onStarted(spec)
    } catch (err) {
      if (ownsScreen()) setFault(String(err instanceof Error ? err.message : err))
    } finally {
      setWorking(false)
      onPending(false)
    }
  }

  if (!active) return null
  const assignments = ROLES.map(({ key, label }) => {
    const role = roles[key]
    const model = options?.models.find((item) => item.id === role.model)
    const effort = (model?.efforts ?? options?.efforts)?.find((item) => item.id === role.effort)
    return { label, model: model?.label || role.model || '미선택', effort: effort?.label || role.effort || '기본' }
  })
  const allowances = [['시간 (분)', minutes, setMinutes], ['호출 (턴)', calls, setCalls], ['토큰', tokens, setTokens]] as const
  const step = (by: number) => setStages(String(Math.min(10, Math.max(1, Math.floor(Number(stages) || 0) + by))))
  return (
    <section ref={form} className="plan-page" aria-label="계획 세우기">
      <div className="plan-body">
        <div className="plan-writing">
          <div className="plan-heading">
            <h2><ListChecks />계획 세우기</h2>
            <button type="button" aria-label="취소" disabled={working} onClick={onClose}><X /></button>
          </div>
          <label className="block space-y-1">
            <span className="font-heading text-[11px] font-semibold text-faint">목표</span>
            <textarea className={field} rows={2} value={goal} onChange={(e) => setGoal(e.target.value)} />
          </label>
          <label className="block space-y-1">
            <span className="font-heading text-[11px] font-semibold text-faint">맥락 — 진행 상황, 막힌 것, 꼭 볼 문서</span>
            <textarea className={field} rows={3} value={context} onChange={(e) => setContext(e.target.value)} />
          </label>
          <div className="flex gap-3">
            <label className="block flex-1 space-y-1">
              <span className="font-heading text-[11px] font-semibold text-faint">폴더 이름 (docs/plans/…)</span>
              <input className={`${field} font-mono`} placeholder="비우면 자동" value={slug}
                onChange={(e) => setSlug(e.target.value)} />
            </label>
            <div className="plan-stages space-y-1">
              <span>단계 수</span>
              <div className="step-control">
                <button type="button" aria-label="단계 수 줄이기" onClick={() => step(-1)}><Minus /></button>
                <input type="number" min={1} max={10} aria-label="단계 수" placeholder="자동" value={stages}
                  onChange={(e) => setStages(e.target.value)} />
                <button type="button" aria-label="단계 수 늘리기" onClick={() => step(1)}><Plus /></button>
              </div>
            </div>
          </div>
        </div>
        <aside>
          <h3><SlidersHorizontal />계획 설정</h3>
          <details>
            <summary aria-label="역할별 모델">
              <Users /><strong>역할별 모델</strong><ChevronDown />
              <span className="plan-preview plan-roles">
                {assignments.map(({ label, model, effort }) => <span key={label}>
                  <span>{label}</span><b>{model}</b><span>{effort}</span>
                </span>)}
              </span>
            </summary>
          <div className="space-y-2">
            {ROLES.map((r) => (
              <div key={r.key} className="flex items-center gap-3">
                <div className="w-16 shrink-0 font-heading text-[11px] font-semibold" title={r.note}>{r.label}</div>
                <Toolbar value={roles[r.key]} options={options} busy={working}
                  onChange={(next) => setRoles((prev) => ({ ...prev, [r.key]: next }))} />
              </div>
            ))}
          </div>
          </details>
          <details>
            <summary aria-label="사용 한도">
              <Gauge /><strong>사용 한도</strong><ChevronDown />
              <span className="plan-preview plan-limits">
                {allowances.map(([label, value]) => <span key={label}>{label}
                  <b>{value ? Number(value).toLocaleString() : '—'}</b>
                </span>)}
              </span>
            </summary>
          <div className="flex gap-3">
            {allowances
              .map(([label, value, set]) => (
                <label key={label} className="block flex-1 space-y-1">
                  <span className="font-heading text-[11px] font-semibold text-faint">{label}</span>
                  <input className={field} type="number" min={1} required value={value}
                    onChange={(e) => set(e.target.value)} />
                </label>
              ))}
          </div>
          </details>
          {fault && <p role="alert" className="whitespace-pre-wrap text-destructive">{fault}</p>}
        </aside>
      </div>
      <footer><span className="mr-auto truncate">docs/plans/{slug || '…'}</span>
        <Btn disabled={working} onClick={onClose}>취소</Btn>
        <Btn tone="primary" disabled={!ready} onClick={() => void submit()}>{working ? '시작하는 중…' : '계획 시작 ▸'}</Btn>
      </footer>
    </section>
  )
}

const RUNNING = ['collect', 'research', 'outline', 'stages', 'validate', 'publish']

/** A plan spec's run: where it is, what it spent against what was allowed,
 *  the questions waiting on the person, and resume or cancel. */
export function PlanStatus({ spec, onChanged, korean = true }: { spec: Spec; onChanged: () => void; korean?: boolean }) {
  const p = spec.planning!
  const [working, setWorking] = useState(false)
  const [fault, setFault] = useState('')

  const act = async (fn: () => Promise<unknown>) => {
    setFault('')
    setWorking(true)
    try {
      await fn()
      onChanged()
    } catch (err) {
      setFault(String(err instanceof Error ? err.message : err))
    } finally {
      setWorking(false)
    }
  }
  const role = (r: PlanRole) => `${r.model || '기본'}${r.effort ? ` · ${r.effort}` : ''}`

  return (
    <div className="space-y-2">
      <div className="font-heading text-[11px] font-semibold text-faint">계획</div>
      <div>
        {api.PLAN_PHASE[p.phase]}
        {p.stopped && <span className="text-destructive"> — {api.PLAN_STOP[p.stopped.reason] ?? p.stopped.reason}
          {p.stopped.detail && <span className="block whitespace-pre-wrap text-[11.5px]">{p.stopped.detail}</span>}</span>}
      </div>
      <div className="text-[11.5px] text-muted-foreground">
        {p.limits ? <>시간 {Math.round(p.spent.seconds)}/{p.limits.seconds}초 · 턴 {p.spent.calls}/{p.limits.calls}
          · 토큰 {p.spent.tokens.toLocaleString()}/{p.limits.tokens.toLocaleString()} · 도구 {p.spent.tools}</>
          : <span>리팩터링 계획 · 사용량은 실행 카드의 상세에서 확인한다</span>}
        {p.overrun && <span className="text-destructive"> · 토큰 한도를 넘었다 ({p.overrun.tokens.toLocaleString()})</span>}
        {p.spent.unknown && <span className="text-destructive"> · 사용량을 모르는 턴이 있다 — 쓴 양은 적어도 이만큼이다</span>}
      </div>
      <div className="text-[11.5px] text-muted-foreground">
        계획자 {role(p.roles.planner)} · 수정자 {role(p.roles.reviser)} · 리뷰어 {role(p.roles.reviewer)}
      </div>
      {p.phase === 'clarify' && (
        <div className="rounded-lg border border-border p-4">
          <Questions key={p.questions_rev} korean={korean} disabled={working} allowCustom={false}
            questions={p.questions.map((q) => ({ id: q.id, question: q.question,
              options: q.options.map((o) => ({ label: o.label, description: o.note })) }))}
            onSubmit={(answers) => void act(() => api.answerPlan(spec.id, p.questions_rev,
              p.questions.map((q, i) => ({ id: q.id, choice: answers[i] }))))} />
        </div>
      )}
      {p.source_manifest && (
        <ul className="space-y-0.5 text-[11.5px]">
          {p.source_manifest.map((s) => (
            <li key={s.id}>· {s.id} {s.kind === 'web'
              ? <a className="underline" href={s.url} target="_blank" rel="noreferrer">{s.title}</a>
              : <code className="font-mono">{s.url}</code>}</li>
          ))}
        </ul>
      )}
      {p.publication.pr && <a className="underline" href={p.publication.pr.url} target="_blank" rel="noreferrer">
        PR #{p.publication.pr.number}</a>}
      <div className="flex gap-2">
        {p.phase === 'stopped' && <Btn tone="primary" disabled={working} onClick={() => void act(() => api.resumePlan(spec.id))}>재개</Btn>}
        {(p.phase === 'clarify' || RUNNING.includes(p.phase)) && (
          <Btn tone="danger" disabled={working} onClick={() => void act(() => api.cancelPlan(spec.id))}>취소</Btn>
        )}
      </div>
      {fault && <p role="alert" className="text-destructive">{fault}</p>}
    </div>
  )
}
