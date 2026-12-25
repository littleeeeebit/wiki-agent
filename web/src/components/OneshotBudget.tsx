import { useState } from 'react'
import { Btn } from '@/components/Modal'
import { api, type BudgetView, type SpecView } from '@/lib/oneshot'
import { cn } from '@/lib/utils'

type Act = (fn: () => Promise<SpecView>) => Promise<boolean>

const STATUS_STYLE: Record<BudgetView['status'], { label: string; cls: string }> = {
  free_only: { label: '무료 검사만 사용', cls: 'bg-secondary text-muted-foreground' },
  approved: { label: '승인됨', cls: 'bg-ok/15 text-ok' },
  redesigning: { label: '예산 맞춰 재설계 중', cls: 'bg-progress/15 text-progress' },
  needs_approval: { label: '승인 필요', cls: 'bg-wait/15 text-wait' },
  budget_exhausted: { label: '예산 소진 · 재승인 필요', cls: 'bg-destructive/15 text-destructive' },
}

const GUIDE_ITEMS: { key: 'why' | 'what' | 'models' | 'usage' | 'criteria' | 'positive' | 'negative'; label: string }[] = [
  { key: 'why', label: '1. 왜 쓰는지' },
  { key: 'what', label: '2. 무엇을 보는지' },
  { key: 'models', label: '3. 어떤 모델을 쓰는지' },
  { key: 'usage', label: '4. 얼마나 쓰는지' },
  { key: 'criteria', label: '5. 평가 기준' },
  { key: 'positive', label: '6. 긍정 방향 (합격 기준)' },
  { key: 'negative', label: '7. 부정 방향 (실패·위험 신호)' },
]

const SAVING_HINTS = new Set(['fewer_calls', 'cheaper_model', 'more_free_checks'])
const TOL = 0.005

function fmtUsd(value: number) {
  return `$${Number.isFinite(value) ? value.toFixed(2) : '0.00'}`
}

function BudgetCard({ repo, budget, busy, act }: { repo: string; budget: BudgetView; busy: boolean; act: Act }) {
  const [open, setOpen] = useState(budget.needs_approval)
  const [drafts, setDrafts] = useState<Record<string, string>>(() =>
    Object.fromEntries(budget.categories.map((c) => [c.id, (c.approved_usd ?? c.estimated_usd).toFixed(2)])),
  )
  const [hints, setHints] = useState<string[]>([])
  const [note, setNote] = useState('')
  const badge = STATUS_STYLE[budget.status]

  const parsedBudgets: Record<string, number> = {}
  let invalid = false
  for (const c of budget.categories) {
    const raw = drafts[c.id] ?? c.estimated_usd.toFixed(2)
    const num = Number(raw)
    if (raw.trim() === '' || !Number.isFinite(num) || num < 0) {
      invalid = true
      parsedBudgets[c.id] = 0
    } else {
      parsedBudgets[c.id] = Math.round(num * 100) / 100
    }
  }
  const submittedTotal = Math.round(Object.values(parsedBudgets).reduce((acc, v) => acc + v, 0) * 100) / 100
  const hasHintsOrNote = hints.length > 0 || note.trim().length > 0
  const sameAll = budget.categories.every((c) => Math.abs(parsedBudgets[c.id] - c.estimated_usd) <= TOL)
  const topUpOnly = budget.trigger === 'budget_exhausted' && !hasHintsOrNote
    && submittedTotal > budget.spent_total_usd + TOL
    && budget.categories.every((c) => (
      parsedBudgets[c.id] >= c.spent_usd
      && (!(c.spent_usd > 0 && c.approved_usd != null && c.spent_usd >= c.approved_usd - TOL)
        || parsedBudgets[c.id] > c.spent_usd + TOL)
    ))
  const lowered = submittedTotal < budget.estimated_total_usd - TOL
    || budget.categories.some((c) => parsedBudgets[c.id] < c.estimated_usd - TOL)
    || hints.some((h) => SAVING_HINTS.has(h))
  const directApprove = (budget.trigger !== 'budget_exhausted' && !hasHintsOrNote && sameAll) || topUpOnly
  const unchangedExhausted = budget.trigger === 'budget_exhausted' && !hasHintsOrNote && !topUpOnly
    && budget.categories.every((c) => Math.abs(parsedBudgets[c.id] - (c.approved_usd ?? c.estimated_usd)) <= TOL)

  const preview = unchangedExhausted
    ? '소진된 예산을 늘리거나, 비용을 줄일 금액·방향을 선택해 주세요.'
    : directApprove
      ? topUpOnly
        ? `소진된 예산을 ${fmtUsd(submittedTotal)}로 늘려 바로 이어서 진행합니다.`
        : `현재 예상 금액(${fmtUsd(submittedTotal)}) 그대로 승인하고 진행합니다.`
      : lowered
        ? `예산(${fmtUsd(submittedTotal)})과 요청 방향에 맞춰 비용을 줄인 새 평가 계획과 견적서를 자동으로 다시 짭니다.`
        : `늘어난 예산(${fmtUsd(submittedTotal)})과 요청 방향에 맞춰 표본·정확도를 높인 새 평가 계획과 견적서를 자동으로 다시 짭니다.`

  function toggleHint(id: string) {
    setHints((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]))
  }

  return (
    <section aria-label="예상 비용 견적서" className={cn(
      'rounded-lg border px-4 py-3 text-[13px]',
      budget.needs_approval ? 'border-wait/50 bg-wait/5' : 'border-border bg-card',
    )}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <button type="button" onClick={() => setOpen((v) => !v)}
          className="flex min-w-0 flex-wrap items-center gap-2 text-left">
          <span className="font-heading text-[14px] font-semibold">
            {budget.slice ? `${budget.slice} · ` : ''}예상 비용 견적서
          </span>
          <span className={cn('rounded-full px-2 py-0.5 text-[11.5px] font-medium', badge.cls)}>
            {badge.label}
          </span>
          <span className="font-mono text-[12px] text-muted-foreground tabular-nums">
            {budget.categories.length === 0
              ? '유료 평가 없음 ($0.00)'
              : (
                <>
                  예상 {fmtUsd(budget.estimated_total_usd)} · 사용 {fmtUsd(budget.spent_total_usd)}
                  {budget.approved_total_usd != null && ` · 승인 ${fmtUsd(budget.approved_total_usd)}`}
                </>
              )}
          </span>
        </button>
        <Btn tone="ghost" onClick={() => setOpen((v) => !v)}>{open ? '접기' : '견적서 보기'}</Btn>
      </div>

      {open && budget.categories.length === 0 && (
        <div className="mt-3 border-t border-border pt-3">
          <p className="rounded-md bg-secondary/60 px-3 py-2 text-[13px] text-muted-foreground">
            이번 조각은 유료 LLM이나 외부 유료 API 호출 없이 무료 검사로만 진행됩니다. 별도 비용 승인이 필요하지 않습니다.
          </p>
        </div>
      )}

      {open && budget.categories.length > 0 && (
        <div className="mt-4 flex flex-col gap-4 border-t border-border pt-4">
          {budget.needs_approval && (
            <p role="alert" className="rounded-md bg-wait/10 px-3 py-2 text-[13px]">
              {budget.trigger === 'budget_exhausted'
                ? '승인해 주신 예산을 모두 사용했습니다. 아래 금액을 조정하거나 방향을 적어 [이대로 적용]을 눌러 주세요.'
                : '새로운 평가 계획에 유료 API 호출이 포함되어 있습니다. 아래 내용을 확인하고 금액을 그대로 두거나 조정한 뒤 [이대로 적용]을 눌러 주세요.'}
            </p>
          )}

          <dl className="grid grid-cols-1 gap-2 rounded-md border border-border bg-background px-4 py-3 md:grid-cols-2">
            {GUIDE_ITEMS.map(({ key, label }) => {
              const raw = budget.guide[key]
              const value = Array.isArray(raw) ? raw.join(', ') : raw
              return (
                <div key={key} className="flex flex-col gap-0.5">
                  <dt className="text-[11.5px] font-semibold text-faint">{label}</dt>
                  <dd className="text-[13px] leading-relaxed text-foreground">{value}</dd>
                </div>
              )
            })}
          </dl>

          <div className="overflow-x-auto rounded-md border border-border bg-background">
            <table className="w-full text-left text-[13px] [&_td]:border-t [&_td]:border-border [&_td]:px-3 [&_td]:py-2 [&_th]:px-3 [&_th]:py-2">
              <thead className="bg-card text-[11.5px] text-faint">
                <tr>
                  <th>분야</th>
                  <th>사용 모델·대상</th>
                  <th className="text-right">누적 사용</th>
                  <th className="text-right">예산 (USD)</th>
                </tr>
              </thead>
              <tbody>
                {budget.categories.map((c) => (
                  <tr key={c.id}>
                    <td className="align-top">
                      <details>
                        <summary className="cursor-pointer font-medium">{c.label}</summary>
                        <p className="mt-1 text-[12px] text-muted-foreground">{c.summary}</p>
                        <dl className="mt-2 flex flex-col gap-1 text-[12px]">
                          {GUIDE_ITEMS.map(({ key, label }) => {
                            const raw = c.guide[key]
                            return (
                              <div key={key}>
                                <dt className="inline font-semibold text-faint">{label}: </dt>
                                <dd className="inline text-foreground">{Array.isArray(raw) ? raw.join(', ') : raw}</dd>
                              </div>
                            )
                          })}
                        </dl>
                      </details>
                    </td>
                    <td className="align-top text-[12px] text-muted-foreground">{c.models.join(', ')}</td>
                    <td className="align-top text-right font-mono text-[12px] tabular-nums">{fmtUsd(c.spent_usd)}</td>
                    <td className="align-top text-right">
                      <input
                        aria-label={`${c.label} 예산`}
                        type="number"
                        min="0"
                        step="0.05"
                        value={drafts[c.id] ?? c.estimated_usd.toFixed(2)}
                        onChange={(e) => setDrafts((prev) => ({ ...prev, [c.id]: e.target.value }))}
                        className="w-24 rounded-md border border-input bg-background px-2 py-1 text-right font-mono text-[12.5px] tabular-nums"
                      />
                    </td>
                  </tr>
                ))}
                <tr className="bg-card font-semibold">
                  <td colSpan={2}>합계</td>
                  <td className="text-right font-mono text-[12px] tabular-nums">{fmtUsd(budget.spent_total_usd)}</td>
                  <td className="text-right font-mono text-[13px] tabular-nums">{fmtUsd(submittedTotal)}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <div className="flex flex-col gap-2">
            <div className="flex flex-wrap gap-1.5">
              {budget.hints.map((h) => {
                const active = hints.includes(h.id)
                return (
                  <button
                    key={h.id}
                    type="button"
                    aria-pressed={active}
                    onClick={() => toggleHint(h.id)}
                    className={cn(
                      'rounded-full border px-3 py-1 text-[12px] transition-colors',
                      active
                        ? 'border-wait bg-wait/15 text-foreground'
                        : 'border-border bg-background text-muted-foreground hover:text-foreground',
                    )}
                  >
                    {h.label}
                  </button>
                )
              })}
            </div>
            <input
              type="text"
              aria-label="예산 조정 메모"
              maxLength={500}
              placeholder="예: 핵심 시나리오만 남기고 표본 수를 절반으로 줄여 줘 (비워 둬도 됩니다)"
              value={note}
              onChange={(e) => setNote(e.target.value)}
              className="w-full rounded-md border border-input bg-background px-3 py-2 text-[13px]"
            />
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="text-[12.5px] text-muted-foreground">{preview}</p>
            <Btn
              tone={budget.needs_approval ? 'wait' : 'primary'}
              disabled={busy || invalid || unchangedExhausted || budget.status === 'redesigning'}
              onClick={() => void act(() => api.budgetApply(repo, {
                plan_fingerprint: budget.plan_fingerprint,
                budgets: parsedBudgets,
                hints,
                note: note.trim(),
              }))}
            >
              이대로 적용
            </Btn>
          </div>
        </div>
      )}
    </section>
  )
}

export function OneshotBudget({ repo, view, busy, act }: { repo: string; view: SpecView; busy: boolean; act: Act }) {
  const budget = view.budget
  if (!budget) return null
  const key = `${budget.slice}:${budget.plan_fingerprint}:${budget.status}:${budget.estimated_total_usd}`
  return <BudgetCard key={key} repo={repo} budget={budget} busy={busy} act={act} />
}
