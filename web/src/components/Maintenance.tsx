import { useEffect, useState } from 'react'
import { Bug, Sparkles } from 'lucide-react'
import { get, json } from '@/lib/api'
import type { Intake, Spec } from '@/lib/api'
import { Btn, Modal } from '@/components/Modal'
import { Picker } from '@/components/Toolbar'
import { useMainState } from '@/components/VerifyMain'
import { cn } from '@/lib/utils'

/** The maintenance app's one flow (docs/plans/maintenance, step 4): every task walks these five. */
export const STAGES = ['명세', '구현', '리뷰', '자동 검증', '머지'] as const

/** Where a task stands in the flow. A stop keeps the place it stopped at. */
export function stageOf(spec: Spec): number {
  const s = spec.state
  if (s === '정리됨') return 0
  if (s === '작업 중' || (s === '멈춤' && !spec.pr)) return 1
  if (spec.validation?.phase === 'final_running') return 3
  if (s === '머지 가능' || s === '머지 대기') return 4
  return 2
}

/** The rail's groups, in the order a person reads them: what is stuck first, then the flow backwards. */
export const RAIL_GROUPS = ['멈춤', '머지 가능', '자동 검증 중', '리뷰 중', '구현 중', '명세 대기'] as const

export function railGroup(spec: Spec): (typeof RAIL_GROUPS)[number] {
  if (spec.state === '멈춤') return '멈춤'
  return (['명세 대기', '구현 중', '리뷰 중', '자동 검증 중', '머지 가능'] as const)[stageOf(spec)]
}

/** What the person does next, in one line; the stage's own button sits beside it. */
function next(spec: Spec, stage: number): string {
  if (spec.state === '멈춤') return `멈춤 — ${spec.stopped?.reason ?? '이유 없음'}. 에이전트 탭에서 답하거나 [재개] 한다.`
  const final = spec.validation?.final
  const jobs = final?.verification?.jobs
  if (jobs?.length && final?.head === spec.approved) {
    const progress = `GitHub CI ${jobs.filter(j => j.conclusion === 'success').length}/${jobs.length} 통과`
    if (stage === 3) return `${progress} · 최종 검증을 통과하면 머지할 수 있습니다.`
    if (spec.state.startsWith('고치는 중') && final?.verification?.conclusion === 'failure') {
      return `${progress} · 실패한 검사를 자동 수정한 뒤 다시 리뷰합니다.`
    }
  }
  if (spec.state.startsWith('고치는 중')) return '에이전트가 문제를 수정한 뒤 다시 검사와 리뷰를 받는다.'
  return [
    '명세를 읽고 에이전트 탭의 명세 카드에서 [시작] 을 누른다.',
    '에이전트가 구현하고 PR 을 올린다. 물으면 에이전트 탭에서 답한다.',
    '리뷰 루프가 돈다. 허용되면 다음 단계로 넘어간다.',
    '서버가 리뷰를 통과한 커밋을 검증한다. 검사에 실패하면 에이전트가 수정하고 다시 리뷰를 받는다.',
    '리뷰 탭에서 [머지] 를 누른다.',
  ][stage]
}

/** The task's head in the maintenance window: the five stages, the next step and its button. */
export function TaskStages({ spec }: { spec: Spec }) {
  const stage = stageOf(spec)
  const stopped = spec.state === '멈춤'
  return <div className="shrink-0 max-h-[40dvh] overflow-auto border-b border-border bg-card px-4 py-3">
    <ol aria-label="단계" className="flex flex-wrap items-center gap-1.5 text-[14px]">
      {STAGES.map((label, i) => {
        return <li key={label} className="flex items-center gap-1.5">
          {i > 0 && <span aria-hidden className={cn('h-px w-2 sm:w-5', i <= stage ? 'bg-foreground/40' : 'bg-border')} />}
          <span aria-current={i === stage ? 'step' : undefined} className={cn('flex items-center gap-1',
            i < stage ? 'text-muted-foreground' : i === stage ? 'font-semibold text-foreground' : 'text-faint')}>
            <span aria-hidden className={cn('size-2 rounded-full border',
              i < stage ? 'border-transparent bg-foreground/40'
                : i === stage ? (stopped ? 'border-transparent bg-st-stop' : 'border-transparent bg-wait')
                  : 'border-faint')} />
            {label}
          </span>
        </li>
      })}
    </ol>
    <div className={cn('mt-2 rounded-md border px-3 py-2 text-[12.5px] leading-relaxed',
      stopped ? 'border-st-stop/40 bg-st-stop/5' : 'border-wait/40 bg-wait/5')}>
      <p><span className="font-heading text-[11px] font-semibold text-wait">다음</span> {next(spec, stage)}</p>
    </div>
  </div>
}

/** The task pane with nothing picked: what the two entrances do, and the flow every task walks. */
export function NoTask() {
  return <div className="px-5 py-8 text-[13.5px] text-muted-foreground">
    <p className="font-heading text-[15px] font-semibold text-foreground">유지보수할 것을 고른다</p>
    <p className="mt-2">왼쪽 위 <b className="text-foreground">[문제 고치기]</b> 는 메인 앱에서 본 문제를 그 기록째 가져와
      명세를 쓴다. <b className="text-foreground">[기능 추가]</b> 는 새 기능의 명세를 쓴다.</p>
    <p className="mt-2">{STAGES.join(' → ')}. 작업을 고르면 지금 단계와 다음에 누를 곳이 맨 위에 보인다.</p>
  </div>
}

/** The rail's two entrances. */
export function Entrances({ onIntake, folded = false }: { onIntake: (kind: Intake) => void; folded?: boolean }) {
  const doors = [{ kind: 'problem' as const, label: '문제 고치기', Icon: Bug, note: '메인 앱에서 본 문제를 기록째 가져와 고친다' },
    { kind: 'feature' as const, label: '기능 추가', Icon: Sparkles, note: '새 기능의 명세를 쓴다' }]
  if (folded) return <>{doors.map(({ kind, label, Icon, note }) =>
    <button key={kind} type="button" aria-label={label} title={`${label} — ${note}`} onClick={() => onIntake(kind)}
      className="grid size-8 place-items-center rounded-md hover:bg-sidebar-accent"><Icon className="size-4" /></button>)}</>
  return <div className="mb-4 grid grid-cols-2 gap-1.5">{doors.map(({ kind, label, Icon, note }) =>
    <button key={kind} type="button" title={note} onClick={() => onIntake(kind)}
      className={cn('flex h-11 items-center justify-center gap-1.5 rounded-md text-[12.5px] font-semibold',
        kind === 'problem' ? 'bg-primary text-primary-foreground hover:opacity-90' : 'border border-sidebar-border hover:bg-sidebar-accent')}>
      <Icon className="size-3.5" />{label}</button>)}</div>
}

/** Where the main app stands, read through the maintenance server: its current checkout. */
export function MainStatus() {
  const main = useMainState()?.main
  if (!main) return null
  const line = `${main.branch || '분리된 HEAD'} · ${main.head}`
  return <div className="my-2 shrink-0 rounded-lg border border-border bg-card px-3 py-3 text-sm">
    <p className="font-heading text-[11px] font-semibold text-muted-foreground">메인 앱</p>
    <p className="mt-0.5 truncate font-mono text-[12px]" title={line}>{line}</p>
  </div>
}

type Listing = { repos: { repo: string; tasks: { id: string; state: string; goal: string }[] }[] }

const WINDOWS = [{ value: '30', label: '최근 30분' }, { value: '60', label: '최근 1시간' }, { value: '360', label: '최근 6시간' },
  { value: '1440', label: '최근 하루' }, { value: '10080', label: '최근 일주일' }]

const PROBLEM = '[문제 고치기] 아래 문제를 고치는 wiki-agent 명세를 하나 써라. 되묻지 말고 완료 조건은 네가 정해라. '
  + '메인 앱을 건드리지 않고 작업트리나 CI에서 신고된 증상을 재현하고 수정 결과를 검증하는 자동 회귀 검사를 완료 조건에 넣어라. 아래 기록은 메인 앱의 raw/ 에서 읽은 것이다.\n증상: '
export const FEATURE = '[기능 추가] 이것 하나를 wiki-agent 명세로 만들어라. 되묻지 말고 완료 조건은 네가 정해라. 할 일을 줄이지 말고 전부 담아라.\n할 일: '

/** `[문제 고치기]`: pick where the problem showed in the main app; its records ride into the spec conversation. */
export function ProblemIntake({ onSeed, onClose }: { onSeed: (text: string) => void; onClose: () => void }) {
  const [listing, setListing] = useState<Listing | null>(null)
  const [repo, setRepo] = useState('wiki-agent')
  const [task, setTask] = useState('')
  const [minutes, setMinutes] = useState('60')
  const [said, setSaid] = useState('')
  const [busy, setBusy] = useState(false)
  const [fault, setFault] = useState('')
  useEffect(() => {
    get('/api/intake/main').then((r) => json<Listing>(r, '메인 기록')).then(setListing)
      .catch((err) => setFault(String(err instanceof Error ? err.message : err)))
  }, [])
  const tasks = listing?.repos.find((r) => r.repo === repo)?.tasks ?? []
  const write = async () => {
    setBusy(true)
    setFault('')
    try {
      const q = new URLSearchParams({ repo, minutes, ...(task ? { task } : {}) })
      const { text } = await get(`/api/intake/main/context?${q}`).then((r) => json<{ text: string }>(r, '메인 기록'))
      onSeed(`${PROBLEM}${said.trim()}\n\n${text}`)
    } catch (err) {
      setFault(String(err instanceof Error ? err.message : err))
    } finally {
      setBusy(false)
    }
  }
  return <Modal title="문제 고치기" onClose={onClose} foot={<>
    <Btn onClick={onClose}>닫기</Btn>
    <Btn tone="primary" disabled={busy || !listing || !said.trim()} onClick={() => void write()}>
      {busy ? '기록 읽는 중…' : '기록 붙여 명세 쓰기'}</Btn>
  </>}>
    <div className="space-y-3 text-[13.5px]">
      <p className="text-muted-foreground">메인 앱의 기록을 읽기만 합니다. 메인 앱이 꺼져 있어도 됩니다.</p>
      <label className="block"><span className="font-heading text-[11px] font-semibold text-muted-foreground">무엇이 잘못됐나</span>
        <textarea value={said} onChange={(e) => setSaid(e.target.value)} rows={3} autoFocus
          placeholder="예: 리뷰 루프가 R3 에서 멈추고 다시 안 돈다"
          className="mt-1 w-full rounded-md border border-border bg-background p-2 text-[13.5px]" /></label>
      <div className="grid grid-cols-3 gap-2">
        <Picker label="저장소" stacked width="w-full" mono disabled={!listing}
          items={(listing?.repos ?? []).map((r) => ({ value: r.repo, label: r.repo }))} value={repo}
          onPick={(v) => { if (v) { setRepo(v); setTask('') } }} />
        <Picker label="작업" stacked width="w-full" mono disabled={!listing}
          items={[{ value: '', label: '저장소 전체' }, ...tasks.map((t) => ({ value: t.id, label: t.id, note: t.state }))]}
          value={task} onPick={(v) => setTask(v ?? '')} />
        <Picker label="시간" stacked width="w-full" disabled={busy} items={WINDOWS} value={minutes} onPick={(v) => setMinutes(v ?? '60')} />
      </div>
      {fault && <p role="alert" className="text-destructive">{fault}</p>}
    </div>
  </Modal>
}
