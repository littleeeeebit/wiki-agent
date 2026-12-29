import { useState, type ReactNode } from 'react'
import { Btn } from '@/components/Modal'
import { api, type FakeReviewView, type SpecView } from '@/lib/oneshot'

type Act = (fn: () => Promise<SpecView>) => Promise<boolean>

export function OneshotFakeCard({ repo, fakeReview, busy, act, children }: {
  repo: string
  fakeReview: FakeReviewView
  busy: boolean
  act: Act
  children?: ReactNode
}) {
  const [note, setNote] = useState('')
  const upstream = fakeReview.kind === 'upstream'
  const heading = upstream
    ? '이미 완료된 이전 조각의 검사 코드에서 가짜 응답이 발견되었습니다'
    : '잠가 둔 검사 코드에서 가짜 응답이 발견되어 멈췄습니다'
  const intro = upstream
    ? '현재 조각은 이미 합쳐진 이전 조각의 검사 코드를 자동으로 고치지 않습니다. 아래에서 진행 방식을 선택해 주세요.'
    : fakeReview.auto_attempted
      ? '검사 코드 작성 단계로 1회 자동 복구해 보았지만 같은 지적이 다시 나왔습니다. 아래에서 방향을 선택해 주세요.'
      : '검사 코드를 실제 외부 호출로 고치거나, 정당한 예외 검사라면 그대로 유지하고 진행할 수 있습니다.'

  const send = (action: 'rewrite' | 'keep' | 'keep_active' | 'fix_upstream') => {
    void act(() => api.fakeDecision(repo, { action, head: fakeReview.head, owner_slice: fakeReview.owner_slice, note: note.trim() }))
  }

  return (
    <section
      role="alert"
      aria-label="가짜 검사 결정"
      className="flex flex-col gap-4 rounded-lg border border-wait/40 bg-wait/10 px-5 py-4"
    >
      <div className="flex flex-wrap items-center gap-2">
        <p className="font-heading text-[15px] font-semibold">{heading}</p>
        <span className="rounded-full bg-wait/20 px-2 py-0.5 font-mono text-[12px] font-medium tabular-nums">
          {fakeReview.items.length}건
        </span>
      </div>

      <p className="max-w-[48em] text-[13.5px] leading-relaxed text-muted-foreground">{intro}</p>
      {!!fakeReview.remaining_count && (
        <p className="text-[13px]">이 조각을 처리한 뒤 다른 조각 {fakeReview.remaining_count}개의 검사도 차례로 확인합니다.</p>
      )}

      <ul className="flex flex-col gap-2.5">
        {fakeReview.items.map((item, idx) => (
          <li
            key={`${item.file}:${item.location}:${idx}`}
            className="flex flex-col gap-2 rounded-md border border-border bg-card px-4 py-3 text-[13px] leading-relaxed"
          >
            <p className="font-medium">{item.reason}</p>
            {item.design_conflict && (
              <p>승인한 설계의 검사 방식과 실제 서비스 검증 규칙이 충돌합니다. 검사 코드를 바꾸기 전에 허용할 범위를 확인해 주세요.</p>
            )}
            <p className="text-[12.5px] text-muted-foreground">대체된 대상: {item.fake}</p>
            <details className="text-[12px] text-muted-foreground">
              <summary className="cursor-pointer select-none hover:text-foreground">
                상세 위치 및 근거 보기
              </summary>
              <div className="mt-2 flex flex-col gap-1 rounded border border-border bg-muted/30 px-3 py-2 font-mono text-[11.5px] break-all">
                <p><span className="text-faint">파일:</span> {item.file}</p>
                <p><span className="text-faint">관련 설계:</span> {item.breaks.join(', ')}</p>
                <p><span className="text-faint">위치:</span> {item.location}</p>
                {item.target_files.length > 0 && (
                  <p><span className="text-faint">수정 대상:</span> {item.target_files.join(', ')}</p>
                )}
                <p className="whitespace-pre-wrap font-sans"><span className="font-mono text-faint">근거:</span> {item.evidence}</p>
              </div>
            </details>
          </li>
        ))}
      </ul>

      {(fakeReview.has_other_findings || fakeReview.trapped_defects_count > 0) && (
        <div className="flex flex-col gap-1 text-[12.5px] text-muted-foreground">
          {fakeReview.has_other_findings && (
            <p>같은 검토에서 함께 지적된 일반 코드 문제 {fakeReview.other_count}건도 이어지는 구현 단계에서 한꺼번에 처리합니다.</p>
          )}
          {fakeReview.trapped_defects_count > 0 && (
            <p>멈춰 있는 동안 들어온 중복 결함 보고 {fakeReview.trapped_defects_count}건은 아래 선택 시 자동으로 정리합니다.</p>
          )}
        </div>
      )}

      <label className="flex flex-col gap-1.5 text-[12.5px] text-muted-foreground">
        <span>메모 또는 수정 힌트 (선택 — 비워 두고 버튼만 눌러도 바로 진행됩니다)</span>
        <textarea
          value={note}
          onChange={(e) => setNote(e.target.value)}
          rows={2}
          maxLength={2000}
          disabled={busy}
          aria-label="가짜 검사 결정 메모"
          className="w-full resize-y rounded-md border border-border bg-card px-3 py-2 text-[13px] text-foreground"
        />
      </label>

      <div className="flex flex-wrap gap-2">
        {upstream ? (
          <>
            <Btn
              tone="wait"
              className="h-9 justify-center px-4 text-[13px] font-medium"
              disabled={busy}
              onClick={() => send('keep_active')}
            >
              {fakeReview.remaining_count ? '이 조각의 검사를 유지하고 다음 결정으로' : '현재 조각만 계속 진행'}
            </Btn>
            {fakeReview.owner_slice && (
              <Btn disabled={busy} onClick={() => send('fix_upstream')}>
                이전 조각({fakeReview.owner_slice}) 검사 수정
              </Btn>
            )}
          </>
        ) : (
          <>
            <Btn
              tone="wait"
              className="h-9 justify-center px-4 text-[13px] font-medium"
              disabled={busy}
              onClick={() => send('rewrite')}
            >
              {fakeReview.auto_attempted ? '다시 검사 코드 고치기' : '검사 코드 고쳐서 다시 진행'}
            </Btn>
            <Btn disabled={busy} onClick={() => send('keep')}>
              이 검사는 정당하니 그대로 유지하고 진행
            </Btn>
          </>
        )}
        {children}
      </div>
    </section>
  )
}
