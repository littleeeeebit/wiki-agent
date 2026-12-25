import { useState, type ReactNode } from 'react'
import { Btn } from '@/components/Modal'
import { api, type RefusalInfo, type ReqConfirmView, type SpecView } from '@/lib/oneshot'
import { cn } from '@/lib/utils'

type Act = (fn: () => Promise<SpecView>) => Promise<boolean>

export function OneshotConfirm({ repo, confirm, busy, act, children }: {
  repo: string
  confirm: ReqConfirmView
  busy: boolean
  act: Act
  children?: ReactNode
}) {
  const [selected, setSelected] = useState<string[]>([])
  const total = confirm.items.length
  const allSelected = total > 0 && selected.length === total
  const remaining = total - selected.length

  const toggle = (id: string) => {
    setSelected((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]))
  }
  const toggleAll = () => {
    setSelected(allSelected ? [] : confirm.items.map((item) => item.id))
  }

  const approveLabel = selected.length === 0
    ? '변경할 항목을 체크해 주세요'
    : allSelected
      ? `${total}건 모두 변경 승인 · 바로 진행`
      : `${selected.length}건만 승인 · ${remaining}건은 원래대로 다시 작성`

  const hintText = allSelected
    ? '이미 저장된 AI 답안을 바로 통과시키므로 추가 대기나 호출 비용이 들지 않습니다.'
    : selected.length === 0
      ? '원하시는 항목을 체크하거나, 모두 원래대로 유지할 수 있습니다.'
      : '체크한 항목은 변경을 허가하고, 체크 해제한 항목만 원래대로 되돌려 다시 받습니다.'

  return (
    <section role="alert" aria-label="기존 요구사항 변경 확인"
      className="flex flex-col gap-4 rounded-lg border border-wait/40 bg-wait/10 px-5 py-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <p className="font-heading text-[15px] font-semibold">기존 요구사항 변경 확인</p>
          <span className="rounded-full bg-wait/20 px-2 py-0.5 font-mono text-[12px] font-medium tabular-nums">
            {total}건
          </span>
          {confirm.plain_status === 'polishing' && (
            <span className="text-[12px] text-muted-foreground">쉬운 말로 다듬는 중…</span>
          )}
        </div>
        <Btn disabled={busy} onClick={toggleAll}>
          {allSelected ? '전체 해제' : '전체 선택'}
        </Btn>
      </div>

      <p className="max-w-[48em] text-[13.5px] leading-relaxed text-muted-foreground">
        방금 지시를 반영하는 과정에서 AI가 아래 기존 요구사항도 함께 고치려 했습니다.
        함께 바꿀 항목만 체크해 주세요.
      </p>

      <ul className="flex flex-col gap-3">
        {confirm.items.map((item) => {
          const checked = selected.includes(item.id)
          const risky = item.risk === 'remove'
          return (
            <li key={item.id} className={cn(
              'flex flex-col gap-2.5 rounded-md border bg-card px-4 py-3.5 transition-colors',
              checked ? 'border-wait/70' : risky ? 'border-destructive/40' : 'border-border',
            )}>
              <label className="flex cursor-pointer items-start gap-2.5">
                <input
                  type="checkbox"
                  className="mt-1 size-4 shrink-0"
                  checked={checked}
                  disabled={busy}
                  onChange={() => toggle(item.id)}
                />
                <span className="flex min-w-0 flex-1 flex-wrap items-baseline gap-2">
                  <span className="rounded bg-muted px-1.5 py-0.5 font-mono text-[12px] font-semibold">
                    {item.id}
                  </span>
                  <span className="font-heading text-[14px] font-semibold">{item.title}</span>
                  <span className={cn(
                    'rounded-full px-2 py-0.5 text-[11.5px] font-medium',
                    risky ? 'bg-destructive/15 text-destructive' : 'bg-muted text-muted-foreground',
                  )}>
                    {risky ? '삭제/축소 주의' : '내용 수정'}
                  </span>
                </span>
              </label>

              <p className="pl-6 text-[13px] font-medium leading-relaxed">{item.change_summary}</p>

              <div className="ml-6 grid gap-2 text-[13px] leading-relaxed">
                <div className="rounded bg-muted/50 px-3 py-2">
                  <p className="text-[11.5px] font-semibold text-faint">기존 방식</p>
                  <p className="mt-0.5">{item.before_plain}</p>
                </div>
                <div className="rounded border border-wait/30 bg-wait/5 px-3 py-2">
                  <p className="text-[11.5px] font-semibold text-wait">바뀌는 방식</p>
                  <p className="mt-0.5">{item.after_plain}</p>
                </div>
                {item.postconditions_note && (
                  <p className={cn(
                    'text-[12.5px] leading-relaxed',
                    risky ? 'text-destructive' : 'text-muted-foreground',
                  )}>
                    완료 기준 변화: {item.postconditions_note}
                  </p>
                )}
              </div>

              <details className="ml-6 text-[12.5px] text-muted-foreground">
                <summary className="cursor-pointer select-none hover:text-foreground">
                  원문 및 완료 조건 자세히 보기
                </summary>
                <div className="mt-2 flex flex-col gap-2 rounded border border-border bg-muted/30 px-3 py-2.5 leading-relaxed">
                  <div>
                    <p className="font-semibold text-foreground">기존 원문 ({item.before_status || '-'})</p>
                    <p className="mt-0.5 whitespace-pre-wrap">{item.before_text}</p>
                  </div>
                  <div>
                    <p className="font-semibold text-foreground">변경 원문 ({item.after_status || '-'})</p>
                    <p className="mt-0.5 whitespace-pre-wrap">{item.after_text}</p>
                  </div>
                  {item.lost_postconditions.length > 0 && (
                    <div>
                      <p className="font-semibold text-destructive">빠지거나 달라진 기존 완료 조건</p>
                      <ul className="mt-0.5 list-disc pl-5">
                        {item.lost_postconditions.map((line, idx) => <li key={idx}>{line}</li>)}
                      </ul>
                    </div>
                  )}
                  {item.added_postconditions.length > 0 && (
                    <div>
                      <p className="font-semibold text-foreground">새로 추가된 완료 조건</p>
                      <ul className="mt-0.5 list-disc pl-5">
                        {item.added_postconditions.map((line, idx) => <li key={idx}>{line}</li>)}
                      </ul>
                    </div>
                  )}
                </div>
              </details>
            </li>
          )
        })}
      </ul>

      <div className="flex flex-wrap gap-2">
        <Btn
          tone="wait"
          className="h-9 justify-center px-4 text-[13px] font-medium"
          disabled={busy || selected.length === 0}
          onClick={() => void act(() => api.confirmRequirements(repo, confirm.asked, selected))}
        >
          {approveLabel}
        </Btn>
        <Btn
          disabled={busy}
          onClick={() => void act(() => api.confirmRequirements(repo, confirm.asked, []))}
        >
          모두 원래대로 유지 · 빼고 다시 작성
        </Btn>
        {children}
      </div>

      <p className="text-[12.5px] text-muted-foreground">{hintText}</p>

      <details className="text-[12px] text-muted-foreground">
        <summary className="cursor-pointer select-none hover:text-foreground">
          상세 정보 보기 (내부 블록 · 저장된 파일 경로)
        </summary>
        <div className="mt-2 flex flex-col gap-1.5 rounded border border-border bg-card px-3 py-2 font-mono text-[11.5px] break-all">
          <p><span className="text-faint">블록:</span> {confirm.blocks.join(', ')}</p>
          <p><span className="text-faint">사유:</span> {confirm.raw_reason}</p>
          <p><span className="text-faint">저장 파일:</span> {confirm.saved_path}</p>
        </div>
      </details>
    </section>
  )
}

export function RefusalHalt({ title, detail, refusal, children }: {
  title: string
  detail: string
  refusal: RefusalInfo
  children: ReactNode
}) {
  const heading = ['design', 'spec'].includes(refusal.role) ? '설계 답안을 바로 적용할 수 없습니다' : title
  return (
    <section role="alert" className="flex flex-col gap-3 rounded-lg border border-wait/40 bg-wait/10 px-5 py-4">
      <p className="font-heading text-[15px] font-semibold">{heading}</p>
      <p className="max-w-[46em] whitespace-pre-wrap leading-relaxed">{detail}</p>
      <div className="flex flex-wrap gap-2">{children}</div>
      <details className="text-[12px] text-muted-foreground">
        <summary className="cursor-pointer select-none hover:text-foreground">
          상세 정보 보기 (내부 블록 · 저장된 파일 경로)
        </summary>
        <div className="mt-2 flex flex-col gap-1.5 rounded border border-border bg-card px-3 py-2 font-mono text-[11.5px] break-all">
          <p><span className="text-faint">블록:</span> {refusal.blocks.join(', ')}</p>
          <p><span className="text-faint">원문 사유:</span> {refusal.reason}</p>
          <p><span className="text-faint">저장 파일:</span> {refusal.saved_path}</p>
        </div>
      </details>
    </section>
  )
}
