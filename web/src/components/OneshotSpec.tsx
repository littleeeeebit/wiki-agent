import { createContext, useCallback, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import Markdown, { type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Choices } from '@/components/Blocks'
import { Btn, Modal, Zoom } from '@/components/Modal'
import { Board } from '@/components/OneshotBoard'
import { OneshotBudget } from '@/components/OneshotBudget'
import { OneshotConfirm, RefusalHalt } from '@/components/OneshotConfirm'
import { OneshotFakeCard } from '@/components/OneshotFakeCard'
import { DevLock, Input, Owner } from '@/components/OneshotMeasure'
import { SwitchModels } from '@/components/OneshotModels'
import { Calls, Leaked, Needs } from '@/components/OneshotNeeds'
import { PcApprove, PcResults } from '@/components/OneshotPc'
import { sliceProgress, Tell, TELLS, Track } from '@/components/OneshotTrack'
import { OneshotUiPanel } from '@/components/UiImprove'
import type { Answered, RescueOptions, RescuePreview, RevisionPreview, SlicePlan } from '@/lib/oneshot'
import { api, owns, STOP, type Brief, type Decision, type Gate, type Handset, type Palette,
  type PhoneRound, type RunSummary, type SpecView, type Talk, type Tool, kindLabel,
  ownedNotice, toolText,
} from '@/lib/oneshot'
import { InLink } from '@/lib/picture'
import { cn } from '@/lib/utils'

// -- The stage's layouts (`DESIGN.md`, "Oneshot window") ---------------------------------

/** The stage's title, badge and hint, which the window hands down and the layout puts at its top-left. */
export const Lead = createContext<ReactNode>(null)
const RedesignAction = createContext<ReactNode>(null)

function Revision({ view, busy, act }: {
  view: SpecView; busy: boolean; act: (fn: () => Promise<SpecView>) => Promise<boolean>
}) {
  const [branch, setBranch] = useState('')
  const [plan, setPlan] = useState<RevisionPreview>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [text, setText] = useState('')
  const preview = async () => {
    setLoading(true)
    setError('')
    setPlan(undefined)
    try { setPlan(await api.revision(view.repo, branch.trim())) }
    catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setLoading(false) }
  }
  return <details className="shrink-0 px-10 pt-3 text-sm max-[1500px]:px-7 max-[560px]:px-4">
    <summary className="cursor-pointer">기존 작업트리 변경을 원샷에 통합</summary>
    <div className="mt-2 flex max-w-3xl flex-col gap-2">
      <p>현재 빌드에서 이어진 브랜치를 선택하세요. 전체 변경을 새 조각에서 확인합니다. 원본 작업트리와 이전 PR은 그대로 남습니다.</p>
      <div className="flex gap-2">
        <input aria-label="통합할 브랜치" className="min-w-0 grow rounded-md border border-border bg-background px-3 py-2"
          disabled={busy || loading} value={branch} onChange={e => { setBranch(e.target.value); setPlan(undefined); setError('') }} />
        <Btn disabled={busy || loading || !branch.trim()} onClick={() => void preview()}>{loading ? '확인 중…' : '변경 미리보기'}</Btn>
      </div>
      {error && <p role="alert" className="text-destructive">{error}</p>}
      {plan && <>
        <details><summary className="cursor-pointer">{plan.current} · {plan.base.slice(0, 8)} → {plan.head.slice(0, 8)} · 변경 파일 {plan.files.length}개 · 미커밋 {plan.pending.length}개</summary>
          <ul className="max-h-48 overflow-auto break-all">{plan.files.map(f => <li key={f}>{plan.pending.includes(f) && '미커밋 · '}{f}</li>)}</ul>
        </details>
        <p>이미 구현한 조각({plan.slices.join(', ')})의 설계와 계약을 다시 확인하고 전체 실측을 진행합니다. 실측과 리뷰가 모두 승인된 뒤 게시합니다. 자동 병합은 꺼집니다.</p>
        <textarea aria-label="통합 목적과 요구사항" placeholder="유지할 동작과 변경할 요구사항을 적어 주세요." rows={4} maxLength={4000}
          disabled={busy} className="rounded-md border border-border bg-background px-3 py-2" value={text} onChange={e => setText(e.target.value)} />
        <Btn tone="primary" disabled={busy || !text.trim()} onClick={() => void act(() => api.integrate(view.repo, plan, text.trim()))}>새 조각으로 통합하고 원샷 시작</Btn>
      </>}
    </div>
  </details>
}

function SourceExclusions({ view, busy, save }: {
  view: SpecView; busy: boolean; save: (names: string[]) => Promise<boolean>
}) {
  const [text, setText] = useState('')
  const decisions = view.oneshot.source_exclusions ?? []
  const names = decisions.flatMap(x => x.terms)
  const keys = [...new Set(decisions.flatMap(x => x.env ?? []))]
  const next = text.split(/[,\n]/).map(x => x.trim()).filter(Boolean)
  return <details className="shrink-0 px-10 pt-3 text-sm max-[1500px]:px-7 max-[560px]:px-4">
    <summary className="cursor-pointer break-words">프로젝트 전체 제외{names.length ? ` · ${names.join(' · ')}` : ''}
      {view.exclusion_conflict && <span className="block text-destructive">{view.exclusion_conflict} 설계를 수정해야 실행할 수 있습니다.</span>}
    </summary>
    {!!keys.length && <p className="mt-2 break-words">함께 차단된 환경 변수 · {keys.join(' · ')}</p>}
    <p className="my-2 text-muted-foreground">이 원샷의 모든 조각에서 사용할 수 없는 서비스 이름, 도메인, 환경 변수 이름을 쉼표로 구분해 적어 주세요. 키 값은 넣지 마세요.</p>
    <p className="mb-2">등록하면 설계부터 테스트와 실측, 게시까지 검사합니다. 이전 실측과 자동 병합 승인은 무효가 되며, 등록한 항목은 이 화면에서 취소할 수 없습니다.</p>
    <div className="flex flex-wrap items-center gap-2">
      <input aria-label="제외할 이름" value={text} maxLength={4000} disabled={busy}
        className="min-w-0 grow rounded-md border border-border bg-background px-3 py-2"
        onChange={e => setText(e.target.value)} />
      <Btn disabled={busy || !next.length} onClick={async () => { if (await save(next)) setText('') }}>전체 제외 등록</Btn>
    </div>
  </details>
}

/** The work on the left and what it makes or rests on beside it, each scrolling on its own;
 *  under 1100px the side goes below the work and the window scrolls as one. */
export function Split({ label, side, sideLabel, children }: { label: string; side: ReactNode; sideLabel: string; children: ReactNode }) {
  const lead = useContext(Lead)
  return (
    <section aria-label={label} className="grid min-h-[min(100%,40rem)] flex-1 grid-cols-[minmax(0,1fr)_34rem] max-[1500px]:grid-cols-[minmax(0,1fr)_24rem]
      max-[1100px]:flex max-[1100px]:min-h-0 max-[1100px]:flex-none max-[1100px]:flex-col">
      <div className="flex min-h-0 flex-col overflow-y-auto max-[1100px]:shrink-0 max-[1100px]:overflow-visible">
        {lead && <div className="shrink-0 px-10 pt-6 max-[1500px]:px-7 max-[560px]:px-4">{lead}</div>}
        <Lead.Provider value={null}>{children}</Lead.Provider>
      </div>
      <aside aria-label={sideLabel} className="flex min-h-0 flex-col gap-4 overflow-y-auto border-l border-border bg-card px-7 pt-6 pb-0
        max-[1100px]:shrink-0 max-[1100px]:overflow-visible max-[1100px]:border-t max-[1100px]:border-l-0 max-[560px]:px-4">{side}</aside>
    </section>
  )
}

/** One column under the stage's title, with the title's left edge. */
export function Top({ wide, children }: { wide?: boolean; children: ReactNode }) {
  return <div className={cn('flex w-full flex-col gap-5 px-10 pt-6 pb-8 max-[1500px]:px-7 max-[560px]:px-4', !wide && 'max-w-[60rem]')}>{useContext(Lead)}{children}</div>
}

/** A side or card's label. */
export function Title({ children }: { children: ReactNode }) {
  return <h3 className="flex justify-between gap-2 font-heading text-[12px] font-semibold tracking-wide text-faint">{children}</h3>
}

/** The button that sends a decision: larger than the row buttons, and amber, since the run waits on it. */
export const GO = 'h-9 justify-center px-4 text-[13px] font-medium'

/** The decision, held at the bottom of the side while what it decides on scrolls. */
export function Decide({ children }: { children: ReactNode }) {
  return <div className="sticky bottom-0 -mx-7 mt-auto flex flex-col gap-2 border-t border-border bg-card px-7 py-4 max-[560px]:-mx-4 max-[560px]:px-4">
    {children}
    {useContext(RedesignAction)}
  </div>
}

export const Fault = ({ text }: { text: string }) =>
  text ? <p role="alert" className="whitespace-pre-wrap rounded-md bg-destructive/10 px-3 py-2 text-destructive">{text}</p> : null

/** A run that stopped: the reason first, and `[재개]`. */
export function Halt({ title, detail, children }: { title: string; detail: string; children: ReactNode }) {
  return (
    <section role="alert" className="flex flex-col gap-3 rounded-lg border border-wait/40 bg-wait/10 px-5 py-4">
      <p className="font-heading text-[15px] font-semibold">{title}</p>
      <p className="max-w-[44em] whitespace-pre-wrap">{detail}</p>
      <div className="flex flex-wrap gap-2">{children}</div>
    </section>
  )
}

/** A run past S1 (`docs/plans/oneshot/5-screen-pr.md`): the S2 conversation beside the requirements it
 *  gathered, the three gate sheets beside their decisions, the feature board beside the first screen it
 *  makes, and the summary. The server renders every sheet and owns every rule; this view only shows,
 *  folds and collects decisions. */

const error = (err: unknown) => String(err instanceof Error ? err.message : err)

function canRescue(view: SpecView) {
  const o = view.oneshot
  return !o.slices?.length && !o.rescue
    && ['tests', 'build', 'measure', 'review', 'conflict'].includes(view.stage)
}

function draftTarget(view: SpecView) {
  const o = view.oneshot
  return JSON.stringify([view.repo, o.run, view.stage === 'r1' && [o.r1?.round, view.brief?.source],
    canRescue(view) && [view.stage, o.tests_head, o.built_head]])
}

function slicePlan(slices: SlicePlan[], open?: (name: string) => void) {
  return (
    <ol aria-label="조각 계획" className="flex flex-col gap-2 text-[13px] wrap-anywhere">
      {slices.map(s => (
        <li key={s.id}>
          <details open={s.walking_skeleton} onToggle={e => {
            if (e.currentTarget.open && !s.walking_skeleton) open?.(s.id)
          }}>
            <summary className="cursor-pointer font-semibold">
              {s.id} · {s.title} <span className="font-normal text-muted-foreground">
                {s.walking_skeleton ? '첫 백엔드 조각 · 전체 머지 후 화면 작업 시작' : '선행 조각 ' + s.depends_on.join(', ')}
              </span>
            </summary>
            <p>모듈 {s.modules.join(', ')} · 요구 {s.requirements.join(', ')}</p>
            {!!s.verify.smoke.length && <p>스모크 {s.verify.smoke.join(', ')}</p>}
            {!!s.verify.measure.length && <p>실측 {s.verify.measure.join(', ')}</p>}
            {!!s.tests?.length && <p>테스트 {s.tests.join(', ')}</p>}
            {!!s.contract?.length && <p>계약 파일 {s.contract.join(', ')}</p>}
          </details>
        </li>
      ))}
    </ol>
  )
}

function rescueOptions(plan: RescuePreview, options: RescueOptions, edit: (change: RescueOptions) => void) {
  const { warnings, placements, defaults } = plan
  const core = options.core ?? plan.core?.modules ?? []
  const slices = plan.core ? [plan.core, ...(plan.follow_ups ?? [])] : []
  const select = 'min-h-10 max-w-full rounded-md border border-border bg-background px-2 max-[560px]:min-h-11 max-[560px]:text-base'
  const check = 'flex min-h-10 items-center gap-2 max-[560px]:min-h-11'
  const flag = (key: 'slice_merge' | 'close_pr1' | 'adopt_drift' | 'commit_dirty', label: string, initial = false) =>
    <label className={check}><input type="checkbox" checked={options[key] ?? initial}
      onChange={e => edit({ [key]: e.target.checked })} />{label}</label>
  const place = options.place ?? []
  const add = options.add ?? [], drop = options.drop ?? []
  const files = new Set(plan.files)
  return <>
    <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
      <label className="flex flex-wrap items-center gap-2">체크포인트
        <select className={select} value={options.checkpoint ?? plan.checkpoint ?? ''}
          onChange={e => edit({ checkpoint: e.target.value, add: [], drop: [] })}>
          {plan.checkpoints.map(head => <option key={head} value={head}>{head.slice(0, 12)}</option>)}
        </select>
      </label>
      <fieldset className="flex min-w-0 flex-wrap items-center gap-x-4">
        <legend className="float-left me-3 leading-10">S1 핵심 모듈</legend>
        {plan.modules.map(id => <label key={id} className={check}>
          <input type="checkbox" checked={core.includes(id)} disabled={core.length === 1 && core.includes(id)}
            onChange={e => edit({ core: e.target.checked ? [...core, id] : core.filter(x => x !== id), place: [], add: [], drop: [] })} />{id}
        </label>)}
      </fieldset>
    </div>
    <Fault text={plan.blockers.join('\n')} />
    {plan.needs_repin && <details className="text-[13px]">
      <summary className="cursor-pointer">계약 변경 {warnings.blob_diffs.length}개 · 연결되지 않은 사례 {warnings.unmapped_cases.length}개 · 미배정 테스트 {warnings.unassigned_tests.length}개</summary>
      <p>{[...warnings.blob_diffs, ...warnings.unmapped_cases, ...warnings.unassigned_tests].join(', ')}</p>
    </details>}
    {slices.length > 0 && <>
      {slicePlan(slices)}
      <details>
        <summary className="cursor-pointer">계약 파일 배치 {Object.keys(placements).length}개</summary>
        <div className="mt-2 grid max-h-64 gap-1 overflow-y-auto">
          {Object.entries(placements).map(([path, sid]) => {
            const override = place.find(item => item.slice(item.indexOf(':') + 1) === path)
            const others = place.filter(item => item !== override)
            return <label key={path} className="flex items-center justify-between gap-2">
              <code className="min-w-0 text-[12px]">{path}</code>
              <select className={select} value={override?.split(':')[0] ?? ''}
                onChange={e => edit({ place: e.target.value ? [...others, e.target.value + ':' + path] : others })}>
                <option value="">자동 {override ? '' : sid}</option>
                {slices.map(s => <option key={s.id}>{s.id}</option>)}
              </select>
            </label>
          })}
        </div>
      </details>
      <details>
        <summary className="cursor-pointer">S1에 가져올 파일 {files.size}개</summary>
        <div className="mt-2 max-h-64 overflow-y-auto">
          {plan.available_files.map(path => {
            const fixed = path.startsWith('docs/design/') || Object.hasOwn(placements, path)
            const included = add.includes(path) || (files.has(path) && !drop.includes(path))
            return <label key={path} className={check}>
              <input type="checkbox" disabled={fixed} checked={included} onChange={() => edit({
                add: included ? add.filter(p => p !== path) : [...add, path],
                drop: included ? [...drop, path] : drop.filter(p => p !== path),
              })} /><code className="min-w-0 text-[12px]">{path}</code>
            </label>
          })}
        </div>
      </details>
    </>}
    <div className="border-t border-border pt-2">
      {!!warnings.dirty.length && <details>
        <summary className="cursor-pointer">커밋하지 않은 변경 {warnings.dirty.length}개 · S1에서 제외</summary>
        <pre className="max-h-40 overflow-auto font-mono text-[12px] whitespace-pre-wrap">{warnings.dirty.join('\n')}</pre>
      </details>}
      {flag('commit_dirty', '추적하지 않은 파일을 포함해 모든 변경을 oneshot-initial에 커밋')}
      {flag('adopt_drift', '체크포인트의 계약을 채택하고 S1 테스트를 다시 고정')}
      {flag('slice_merge', '리뷰와 검사를 통과한 백엔드 조각 PR 자동 머지', defaults.slice_merge)}
      {defaults.close_pr1 && flag('close_pr1', '기존 PR #1에 S1 링크를 남기고 닫기', true)}
    </div>
    <p className="text-[13px] text-muted-foreground">기존 브랜치와 실측·리뷰 기록은 보존합니다. 새 브랜치에 S1 초안 PR을 열고 {options.adopt_drift ? '계약 테스트' : '빌드'}부터 이어갑니다.</p>
  </>
}

function Redesign({ busy, restart }: { busy: boolean; restart: () => Promise<boolean> }) {
  const [open, setOpen] = useState(false)
  const close = () => setOpen(false)
  return <>
    <Btn tone="ghost" className="h-8 self-center" disabled={busy} aria-haspopup="dialog"
      onClick={() => setOpen(true)}>화면 설계부터 다시 하기</Btn>
    {open && <Modal title="기능 보드로 돌아갈까요?" locked={busy} onClose={close} foot={<>
      <Btn disabled={busy} onClick={close}>취소</Btn>
      <Btn tone="primary" disabled={busy} onClick={async () => { if (!await restart()) close() }}>
        {busy ? '돌아가는 중…' : '기능 보드로 돌아가기'}
      </Btn>
    </>}>
      <div className="space-y-3 text-sm leading-relaxed">
        <p>현재 화면 설계와 화면 빌드·검토 결과를 초기화합니다. 기능 보드에서 사용 빈도와 첫 화면을 확인한 뒤 새 시안을 만들 수 있습니다.</p>
        <p>백엔드와 핵심 기능, 이미 병합한 작업은 그대로 유지됩니다.</p>
      </div>
    </Modal>}
  </>
}

export function OneshotSpec({ repo, onView }: { repo: string; onView?: (view: SpecView) => void }) {
  const [view, setView] = useState<SpecView | null>(null)
  const [fault, setFault] = useState('')
  const [busy, setBusy] = useState(false)
  const [preview, setPreview] = useState<RescuePreview | 'loading' | null>(null)
  const [options, setOptions] = useState<RescueOptions>({})
  const [refreshing, setRefreshing] = useState(false)
  const [confirm, setConfirm] = useState<'stop' | 'pause' | null>(null)
  const rescueGeneration = useRef(0)
  const target = useRef('')
  const cancelPreview = useCallback(() => {
    rescueGeneration.current++
    setPreview(null)
    setOptions({})
    setConfirm(null)
    setRefreshing(false)
  }, [])

  const acted = useRef(0)   // a read sent before the owner's last action finished never replaces what it returned
  const writing = useRef(false)
  const etagRef = useRef('')
  const poll = useRef<{ refresh: () => void; schedule: (working: boolean) => void } | null>(null)
  useLayoutEffect(() => () => { acted.current++; rescueGeneration.current++ }, [repo])
  useEffect(() => { if (view) onView?.(view) }, [view, onView])
  // An answer to the agent's question can wait for its turn to let go before the rewrite starts (`answered`).
  // A stop saved while its worker is still ending, or the owner's turn holding the worktree, keeps the switch
  // shut until it ends: read on while it lasts (`ending`, the Review Loop's stop past the PR too), not on a stop
  // only the owner can move.
  const working = !!view?.working || view?.ui_run?.state === 'running'
    || [...(view?.oneshot.slices ?? []), ...(view?.oneshot.fixes ?? [])].some(s => s.working || s.status === 'merging')
    || (!!view?.stopped && ['asked', 'design_input'].includes(view.stopped.reason) && !!view.oneshot.tell_pending?.some((w) => w.answers || w.review_key))
    || !!view?.ending || view?.proposal?.editing === 'running' || view?.proposal?.editing === 'needed'
    || view?.req_confirm?.plain_status === 'polishing' || view?.proposal?.card?.plain_status === 'polishing'
  // A save can arrive between steps or during a slow read. Coalesce those events into one follow-up read.
  useEffect(() => {
    etagRef.current = ''
    const controller = new AbortController()
    const { signal } = controller
    let timer: number | undefined
    let active = false, fetching = false, queued = false
    function schedule(enabled = active) {
      active = enabled
      window.clearTimeout(timer)
      if (active && !fetching && !document.hidden && !signal.aborted)
        timer = window.setTimeout(() => void read(true), 2500)
    }
    async function read(loud: boolean) {
      window.clearTimeout(timer)
      if (signal.aborted || document.hidden) return
      if (fetching) { queued = true; return }
      fetching = true
      const at = acted.current
      const current = () => !signal.aborted && !writing.current && acted.current === at
      try {
        const result = await api.viewIfChanged(repo, etagRef.current, signal)
        if (!current()) return
        etagRef.current = result.etag
        if (result.unchanged) return
        const next = draftTarget(result.view)
        if (target.current && target.current !== next) cancelPreview()
        target.current = next
        setView(result.view)
      } catch (err) {
        if (loud && current()) setFault(error(err))
      } finally {
        fetching = false
        if (queued) { queued = false; void read(false) }
        else schedule()
      }
    }
    const refresh = () => void read(false)
    poll.current = { refresh, schedule }
    const on = ['spec-changed', 'focus', 'server-resync']
    on.forEach((name) => window.addEventListener(name, refresh))
    document.addEventListener('visibilitychange', refresh)
    void read(true)
    return () => {
      poll.current = null
      controller.abort()
      window.clearTimeout(timer)
      on.forEach((name) => window.removeEventListener(name, refresh))
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [repo, cancelPreview])
  useEffect(() => { poll.current?.schedule(working) }, [repo, working])
  // A turn starting or ending in this spec's worktree opens or shuts the model switch (`ending`): read again.
  const tree = view?.worktree && same(view.worktree)
  useEffect(() => {
    if (!tree) return
    const turned = (e: Event) => {
      const path = (e as CustomEvent<{ path?: string }>).detail?.path
      if (path && same(path) === tree) poll.current?.refresh()
    }
    window.addEventListener('work-turn', turned)
    return () => window.removeEventListener('work-turn', turned)
  }, [tree])

  /** Whether the server took it: a refused answer stays in its box to be sent again. */
  const act = useCallback(async (fn: () => Promise<SpecView>, keepPlan = false) => {
    if (writing.current) return false
    writing.current = true
    const mine = ++acted.current
    if (!keepPlan) cancelPreview()
    setFault('')
    setBusy(true)
    try {
      const next = await fn()
      if (mine !== acted.current) return false
      etagRef.current = ''
      target.current = draftTarget(next)
      setView(next)
      return true
    } catch (err) {
      if (mine === acted.current) setFault(error(err))
      return false
    } finally {
      if (mine === acted.current) {
        acted.current++
        writing.current = false
        setBusy(false)
      }
    }
  }, [cancelPreview])

  const post = useCallback((text: string, asked?: Answered[], turn?: string, defect?: boolean) =>
    act(() => api.tell(repo, text, asked, turn, defect)), [act, repo])

  const inspect = useCallback(async (next: RescueOptions) => {
    const mine = ++rescueGeneration.current
    setFault('')
    setConfirm(null)
    setRefreshing(true)
    setPreview(previous => previous ?? 'loading')
    try {
      const plan = await api.rescuePreview(repo, next)
      if (mine === rescueGeneration.current) setPreview(plan)
    } catch (err) {
      if (mine !== rescueGeneration.current) return
      setPreview(null)
      setFault(error(err))
    } finally {
      if (mine === rescueGeneration.current) setRefreshing(false)
    }
  }, [repo])

  const planKey = JSON.stringify([view?.working, view?.oneshot.inflight?.turn, view?.oneshot.pause_for_rescue, view?.ending,
    options.checkpoint, options.core, options.place, options.add, options.drop, options.adopt_drift])
  const lastPlan = useRef(planKey)
  useLayoutEffect(() => {
    if (lastPlan.current !== planKey && preview && !busy) void inspect(options)
    if (!busy) lastPlan.current = planKey
  }, [planKey, preview, busy, inspect, options])

  if (!view) return <Top><p role="status" className="text-muted-foreground">{fault || '읽는 중…'}</p></Top>
  const o = view.oneshot
  const android = ['android', 'desktop'].includes(o.intent?.kind ?? '')   // the six parts (`oneshot_profile.parts`)
  const idle = !view.working && !view.stopped
  const plan = preview && preview !== 'loading' ? preview : null
  const active = plan?.active_turn
  const edit = (change: RescueOptions) => {
    setConfirm(null)
    setOptions({ ...options, ...change })
  }
  const apply = () => plan && active && void act(() => api.rescue(repo, {
    ...plan.defaults, ...options, digest: plan.digest, turn: active.turn, mode: active.running ? 'stop_and_apply' : 'now',
  }))
  const pause = () => active && void act(() => api.pauseRescue(repo, !active.pause_pending, active.turn), true)
  const ready = plan?.digest && plan.core && !!plan.files?.length && !plan.blockers.length
  const backend = canRescue(view) ? (
    <section aria-label="체크포인트로 조각 분리" className="shrink-0 px-10 pt-4 wrap-anywhere max-[1500px]:px-7 max-[560px]:px-4">
      {!preview ? <Btn className={cn(GO, 'h-auto min-h-9 max-w-full py-2 whitespace-normal')} disabled={busy} onClick={() => void inspect(options)}>
        {o.pause_for_rescue ? '이번 턴 뒤 멈춤 예약됨 · ' : ''}체크포인트로 조각 나누기 · 미리보기</Btn> :
        <div className="flex max-h-[65dvh] flex-col overflow-y-auto rounded-md border border-border bg-card max-[1100px]:max-h-none">
          <fieldset disabled={busy} className="flex min-w-0 shrink-0 flex-col gap-4 p-4">
            <h3 className="font-heading text-[14px] font-semibold">첫 조각과 후속 조각
              {plan && (plan.reason === 'built_head' ? ' · 빌드 통과' : plan.reason === 'measure' ? ' · 실측 승인' :
                plan.reason === 'tests_head' ? ' · 계약 테스트' : '')}</h3>
            {plan && rescueOptions(plan, options, edit)}
          </fieldset>
          <div className="sticky bottom-0 flex flex-wrap items-center gap-2 border-t border-border bg-card px-4 py-3">
            {refreshing && <span role="status">체크포인트 확인 중…</span>}
            {confirm && <p className="basis-full">{confirm === 'stop' ? '진행 중인 턴을 중단하고 지금 조각을 나눌까요?' :
              '이번 턴을 마치고 멈출까요? 조각은 다시 확인한 뒤 나눕니다.'}</p>}
            <Btn className={GO} disabled={busy} onClick={() => confirm ? setConfirm(null) : cancelPreview()}>취소</Btn>
            {active?.running && !active.can_stop && !confirm &&
              <Btn className={GO} disabled={busy || refreshing} onClick={() => void inspect(options)}>다시 확인</Btn>}
            {active && (confirm ?
              <Btn className={GO} tone="wait" disabled={busy || refreshing} onClick={confirm === 'stop' ? apply : pause}>
                {confirm === 'stop' ? '중단하고 분리 확인' : '멈춤 예약 확인'}</Btn> :
              active.running ? <>
                {(active.working || active.turn) && <Btn className={GO} disabled={busy || refreshing}
                  onClick={() => active.pause_pending ? pause() : setConfirm('pause')}>
                  {active.pause_pending ? '멈춤 예약 취소' : '이번 턴이 끝나면 멈추기'}</Btn>}
                <Btn className={GO} tone="wait" disabled={busy || refreshing || !ready || !active.can_stop}
                  onClick={() => setConfirm('stop')}>현재 턴 중단하고 지금 나누기</Btn>
              </> : ready && <Btn className={GO} tone="wait" disabled={busy || refreshing} onClick={apply}>확인하고 조각 나누기</Btn>)}
          </div>
        </div>}
    </section>
  ) : sliceProgress(view, <Btn disabled={busy} onClick={() => void act(async () => {
    await api.resume(repo)
    return api.view(repo) // Resume returns the slice's view. Re-read the concurrent screen stage.
  })}>{view.active_slice} 재개</Btn>)
  // A `kind` stop waits for this kind's next stage to ship: no resume reaches it.
  const switching = view.switchable && (
    <SwitchModels current={o.models} lost={view.lost} busy={busy} save={(m) => act(() => api.switchModels(repo, m))} />)
  const maintenance = view.stopped?.reason === 'maintenance' ? view.maintenance : null
  const resume = <>
    {view.design_review && <>
      {view.stopped?.reason !== 'design_input' && <Btn tone="wait" disabled={busy || !!o.tell_pending?.length}
        onClick={() => void act(() => api.designReview(repo, view.design_review!))}>설계 재검토</Btn>}
      <Btn disabled={busy || !!o.tell_pending?.length}
        onClick={() => void act(() => api.designReview(repo, view.design_review!, true))}>현재 결과로 종료</Btn>
    </>}
    {view.stopped?.reason === 'maintenance' && !maintenance?.can_resume ? <>
      {maintenance?.reason && <p role="status">{maintenance.reason}</p>}
      {maintenance?.needs_server_update && maintenance.can_confirm_ready &&
        <p>서버 변경이 필요하다고 보고됐습니다. 업데이트 없이 재개하면 같은 문제가 반복될 수 있습니다.</p>}
      {maintenance?.can_check && <Btn disabled={busy} onClick={() => void act(() => api.resume(repo))}>환경 검사 후 재개</Btn>}
      {maintenance?.can_confirm_ready && <Btn tone="wait" className={GO} disabled={busy}
        onClick={() => void act(() => api.resume(repo, { confirm_ready: true, handoff_id: maintenance.handoff_id }))}>
        {maintenance.needs_server_update ? '서버 업데이트 없이 강제 재개' : '환경 조치 완료 · 재개'}</Btn>}
    </> : !view.proposal?.blocks_resume && (view.stop_policy
      ? view.stop_policy.can_resume
      : !['kind', 'rekind', 'fake', 'result_kept', 'design_input', 'budget', 'confirm_requirements'].includes(view.stopped?.reason ?? '')) && (
      <Btn tone="wait" className={GO} disabled={busy} onClick={() => void act(() => api.resume(repo))}>재개</Btn>)}
    {switching}
  </>
  const unposted = view.stage !== 'measure' && view.measure?.runs.at(-1)?.comment_error   // told past the measure screen
  const leaked = view.needs?.some((n) => n.leaked || n.unsure)
  const faulted = (fault || !!view.phone_owned?.length || !!unposted || leaked) && (
    <div className="flex shrink-0 flex-col gap-2 px-10 pt-4 max-[1500px]:px-7 max-[560px]:px-4">
      <Fault text={[fault, unposted && `${unposted} — 실측 기록은 원샷 화면에 남아 있다`].filter(Boolean).join('\n')} />
      <Leaked needs={view.needs ?? []} />
      {/* Shown on the run, whatever its stage, until the phone is listed again and the cleanup finishes. */}
      {view.phone_owned?.map((r) => (
        <p key={`${r.serial}-${r.packages.join()}`} role="status" className="rounded-md bg-wait/10 px-3 py-2">
          휴대폰 <span className="font-mono">{r.serial}</span> 에 {ownedNotice(r)}
        </p>
      ))}
      {/* Any stage: a passed round's cleanup can be left pending at R3, where no phone prompt stands. */}
      {!!view.phone_owned?.length && (
        <Btn className="self-start" disabled={busy}
          onClick={() => void act(async () => { await api.phones(repo); return api.view(repo) })}>휴대폰 찾기</Btn>
      )}
    </div>
  )
  const source = view.brief?.source ?? ''
  const ownerScreen = owns(view) && !view.design_review && !view.proposal && view.stopped?.reason !== 'maintenance' && view.stopped?.reason !== 'result_kept'
  const measureSheet = ownerScreen && view.stage === 'measure' && !view.working && !!view.measure?.plan
  const head = view.measure_secrets?.head ?? view.measure?.head ?? ''
  const inputs = view.measure_secrets?.inputs ?? view.measure?.plan?.inputs.filter(x => x.kind === 'secret') ?? []
  const buildInputs = view.stage === 'build' && view.stopped && !working && !o.inflight
    ? view.measure?.plan?.inputs.filter(x => x.kind === 'text' && !x.resolve) : undefined
  const budget = view.budget ? (
    <div className="shrink-0 px-10 pt-4 max-[1500px]:px-7 max-[560px]:px-4">
      <OneshotBudget repo={repo} view={view} busy={busy} act={act} />
    </div>
  ) : null
  const needs = <>
    {!!buildInputs?.length && <section className="grid gap-2 px-10 pt-4 max-[1500px]:px-7 max-[560px]:px-4">
      <h3 className="font-medium">빌드와 실측에 쓸 입력</h3>
      {buildInputs.map(x => <Input key={`${repo}-${head}-${x.id}-${x.env}`} repo={repo} head={head} x={x} busy={busy} act={act} />)}
    </section>}
    {o.run && !working && view.stage !== 'done' && <SourceExclusions key={o.run} view={view} busy={busy}
      save={names => act(() => api.exclude(repo, o.run!, names))} />}
    {o.revision && <p className="shrink-0 px-10 pt-3 text-sm max-[1500px]:px-7 max-[560px]:px-4">
      {o.revision.branch} · {o.revision.files.length}개 변경 · {o.revision.checkpoint.slice(0, 8)}에서 시작 · 실측과 리뷰 승인 후 게시 · 수동 병합
    </p>}
    {!!o.slices?.length && !o.screen && view.stopped && view.active_slice && !working && !view.stop_policy?.decision_required &&
      <Revision key={view.active_slice} view={view} busy={busy} act={act} />}
    {(view.needs?.length || view.secrets_kept?.length || inputs.length) ? (
    <div className="shrink-0 px-10 pt-4 max-[1500px]:px-7 max-[560px]:px-4">
      <Needs key={JSON.stringify([repo, source, head])} needs={view.needs ?? []} kept={view.secrets_kept ?? []}
        inputs={inputs} measureSheet={measureSheet} editable={idle && view.stage === 'r1'} busy={busy}
        give={(id, body) => {
          const input = inputs.find(x => x.id === id)
          return act(() => input ? api.measureGive(repo, head, input, body.value!) : api.give(repo, id, body, source))
        }}
        takeBack={(id) => act(() => api.takeBack(repo, id, source))}
        forget={(env) => act(() => api.forget(repo, env))} />
    </div>
    ) : null}
  </>
  const stopCard = view.stopped && (
    view.stopped.reason === 'fake' && view.fake_review ? (
      <OneshotFakeCard key={`${view.fake_review.head}-${view.fake_review.round}-${view.fake_review.owner_slice}`}
        repo={repo} fakeReview={view.fake_review} busy={busy} act={act}>
        {switching}
      </OneshotFakeCard>
    ) : view.stopped.reason === 'confirm_requirements' && view.req_confirm ? (
      <OneshotConfirm key={view.req_confirm.asked} repo={repo} confirm={view.req_confirm} busy={busy} act={act}>
        {switching}
      </OneshotConfirm>
    ) : view.stopped.reason === 'block' && view.stopped.refusal ? (
      <RefusalHalt title={STOP[view.stopped.reason] ?? view.stopped.reason} detail={view.stopped.detail}
        refusal={view.stopped.refusal}>{resume}</RefusalHalt>
    ) : (
      <Halt title={STOP[view.stopped.reason] ?? view.stopped.reason} detail={view.stopped.detail}>{resume}</Halt>
    )
  )
  if (view.stage === 'spec') {
    return <>{faulted}{needs}<Conversation talk={o.talk ?? []} requirements={view.requirements ?? []} stack={o.stack ?? []}
      android={android} kinds={o.intent?.kinds ?? [o.intent?.kind ?? 'webapp']}
      halt={stopCard}
      busy={busy || !idle} send={(text) => act(() => api.say(repo, text))}
      confirm={(part, choice, tools) => act(() => api.confirmBuild(repo, part, choice, tools))} /></>
  }
  // A kind held at the board (a PC app until its screens ship) shows the features it split, with the stop
  // above and the submission off: the server refuses it as well.
  if (view.stopped?.reason === 'kind' && view.stage === 'board' && view.board) {
    return (
      <>
        {faulted}
        {backend}
        {needs}
        <div className="px-10 pt-4 max-[1500px]:px-7 max-[560px]:px-4">
          <Halt title={STOP[view.stopped.reason] ?? view.stopped.reason} detail={view.stopped.detail}>{switching}</Halt>
        </div>
        <Board name={view.repo} board={view.board} busy submit={async () => undefined} />
      </>
    )
  }
  // A screen waiting on the owner (a measurement to judge, a round, a sheet), stopped or not: they can still speak
  // to the build, and take waiting words in. Each answer installs the new view, so a started rewrite is followed.
  const told = { post, apply: () => act(() => api.applyTell(repo)) }
  const uiDesigning = view.stage === 'r2' && !!view.ui_run && !view.stopped
  const tellBlocked = !!view.stop_policy?.decision_required
  const tell = (!view.working || uiDesigning) && TELLS.includes(view.stage) ? (
    tellBlocked ? (view.stop_policy?.notice ? (
      <div className="shrink-0 px-10 pt-4 pb-6 max-[1500px]:px-7 max-[560px]:px-4">
        <p role="status" className="rounded-md border border-border bg-card px-4 py-3 text-[13px] text-muted-foreground">
          {view.stop_policy.notice}
        </p>
      </div>
    ) : null) : (
      <div className="shrink-0 px-10 pt-4 pb-6 max-[1500px]:px-7 max-[560px]:px-4"><Tell view={view} {...told} /></div>
    )
  ) : null
  const canRedesign = !view.working && !!o.features?.length && (idle
    ? ['phone', 'pc', 'r3'].includes(view.stage)
    : ['build-front', 'critique'].includes(view.stage))
  const redesign = canRedesign && (
    <Redesign key={`${repo}-${o.run}-${view.stage}`} busy={busy} restart={() => act(() => api.uiRedesign(repo))} />
  )
  if (ownerScreen) return <>{faulted}{backend}{budget}{needs}<Owner key={view.active_slice} repo={repo} view={view} busy={busy} act={act} />{tell}</>
  if (view.stopped) {
    return (
      <>{backend}<Track view={view} {...told} act={act} busy={busy} halt={<>
        {view.phone_owned?.length || unposted || leaked ? faulted : <Fault text={fault} />}
        {stopCard}
        {redesign}
        {view.stage === 'r3' && o.pc?.results ? <PcResults title="주인 화면 회차 — 통과" results={o.pc.results} /> : null}
        {budget}
        {needs}
        {view.stage === 'pr' && <DevLock key={repo} view={view} />}
      </>} /></>
    )
  }
  return (
    <>
      {faulted}
      {backend}
      {budget}
      {needs}
      {idle && view.stage === 'r1' && view.sheet && o.r1 && (
        <Sheet key={`r1-${o.run}-${o.r1.round}-${view.brief?.source}`} gate="r1" text={view.sheet} items={view.items ?? []}
          slices={o.design?.slices} merge={o.auto_merge && o.auto_merge.run === o.run && o.auto_merge.r1_round === o.r1.round ? true :
            o.slice_merge && o.slice_merge.run === o.run && o.slice_merge.r1_round === o.r1.round ? false : undefined}
          state={o.r1} busy={busy} brief={view.brief}
          submit={(body) => act(() => api.decide(repo, 'r1', { ...body, source: view.brief?.source }))} />
      )}
      {idle && view.stage === 'board' && view.board && (
        <Board name={view.repo} board={view.board} busy={busy} submit={(f, line, direct) => act(() => api.board(repo, f, line, direct))} />
      )}
      {uiDesigning && view.ui_run && (
        <OneshotUiPanel key={view.ui_run.id} repo={repo} run={view.ui_run} busy={busy} onRefresh={() => poll.current?.refresh()}
          onReopenBoard={(rid) => act(() => api.uiReopenBoard(repo, rid))}
          onAdopt={(cid) => act(() => api.uiAdopt(repo, view.ui_run!.id, cid))} />
      )}
      {idle && view.stage === 'r2' && !view.ui_run && view.front_sheet && o.r2 && (
        <Sheet key={`r2-${o.r2.round}-${view.front_brief?.source}`} gate="r2" text={view.front_sheet}
          items={view.front_items ?? []} state={o.r2} busy={busy} palettes={o.front?.tokens.palettes ?? []}
          brief={view.front_brief}
          reopen={() => act(() => api.decide(repo, 'r2', { reopen: true, source: view.front_brief?.source }))}
          submit={(body) => act(() => api.decide(repo, 'r2', { ...body, source: view.front_brief?.source }))} />
      )}
      <RedesignAction.Provider value={redesign}>
        {idle && view.stage === 'phone' && (
          <PhonePick repo={repo} round={o.phone} busy={busy} act={act} />
        )}
        {/* The approval starts the round. Keyed by the plan, so another plan starts with nothing allowed. */}
        {idle && view.stage === 'pc' && view.pc_plan && (
          <PcApprove key={JSON.stringify(view.pc_plan)} repo={repo} view={view} plan={view.pc_plan} busy={busy} act={act} />
        )}
        {idle && view.stage === 'r3' && view.r3_sheet && o.r3 && (
          <Sheet key={`r3-${o.r3.round}-${view.r3_brief?.source}`} gate="r3" text={view.r3_sheet}
            items={view.r3_items ?? []} state={o.r3} busy={busy} brief={view.r3_brief}
            submit={(body) => act(() => api.decide(repo, 'r3', { ...body, source: view.r3_brief?.source }))} />
        )}
      </RedesignAction.Provider>
      {tell}
      {view.stage === 'done' && view.summary && <Finished summary={view.summary} />}
      {/* Past the PR the Review Loop runs the work: stopped there, its cell and reviewer change here. */}
      {view.stage === 'done' && switching && <div className="px-10 pb-6 max-[1500px]:px-7 max-[560px]:px-4">{switching}</div>}
      {view.stage === 'pr' && <DevLock key={repo} view={view} />}
      {view.working && !uiDesigning && view.stage !== 'done' && <Track view={view} act={act} busy={busy} halt={view.working === 'phone' && (
        <section aria-label="휴대폰 회차" className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-card px-5 py-4">
          {o.phone?.emulator ? <p>관리 에뮬레이터에서 화면과 시나리오를 검사하는 중이다.</p> :
            <p>휴대폰 <span className="font-mono">{o.phone?.serial}</span> 에서 화면과 시나리오를 검사하는 중이다. 끝나면 설치한 앱을 지운다.</p>}
          <Btn disabled={busy} onClick={() => void act(() => api.stopPhone(repo))}>멈춤</Btn>
        </section>
      ) || view.working === 'pc' && (
        <section aria-label="주인 화면 회차" className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-card px-5 py-4">
          <p>내 화면에서 고정 창과 앱을 띄워 {(o.pc?.ran ?? o.pc?.approval)?.checks.join(', ')} 을 검사하는 중이다. 끝나면 띄운 것을 모두 닫는다.</p>
          <Btn disabled={busy} onClick={() => void act(() => api.stopPc(repo))}>멈춤</Btn>
        </section>
      )} />}
    </>
  )
}

// -- The phone round before R3 -------------------------------------------------------------

/** The prompt to connect the owner's phone: the phones the run's own ADB server lists, one picked by its
 *  serial, and whether a passing app stays on it. The last round's outcome and any unfinished cleanup sit
 *  beside it. The server owns every rule; a refused pick comes back as the fault. */
function PhonePick({ repo, round, busy, act }: {
  repo: string; round?: PhoneRound; busy: boolean; act: (fn: () => Promise<SpecView>) => Promise<boolean>
}) {
  const [found, setFound] = useState<{ devices: Handset[] } | null>(null)
  const [pending, setPending] = useState('')
  const [pairAddress, setPairAddress] = useState('')
  const [code, setCode] = useState('')
  const [address, setAddress] = useState('')
  const [notice, setNotice] = useState('')
  const [fault, setFault] = useState('')
  const [serial, setSerial] = useState(round?.serial ?? '')
  const [keep, setKeep] = useState(!!round?.keep)
  const disabled = busy || !!pending
  const field = 'mt-1 w-full min-w-0 rounded-md border border-border bg-background px-3 py-2 font-mono max-[560px]:text-base'
  async function look(action: 'list' | 'pair' | 'connect') {
    setFault('')
    setNotice('')
    setPending(action)
    try {
      if (action === 'pair') {
        setCode('')
        await api.phonePair(repo, pairAddress.trim(), code)
        setNotice('페어링을 마쳤다. 무선 디버깅 화면으로 돌아가 연결 주소를 입력한다.')
        return
      }
      setFound(action === 'connect' ? await api.phoneConnect(repo, address.trim()) : await api.phones(repo))
      if (action === 'connect') setNotice('연결을 마쳤다. 아래 목록에서 검사할 휴대폰을 고른다.')
      await act(() => api.view(repo))   // a cleanup the listing finished leaves the run's notice
    } catch (err) { setFault(error(err)) } finally { setPending('') }
  }
  const ready = found?.devices.filter((d) => d.state === 'device') ?? []
  const high = round?.findings?.filter((f) => f.severity === 'high') ?? []
  return (
    <Split label="휴대폰 회차" sideLabel="연결된 휴대폰" side={<>
      <Title><span>연결된 휴대폰</span><span className="font-mono">{found ? ready.length : ''}</span></Title>
      <Btn disabled={disabled} onClick={() => void look('list')}>{pending === 'list' ? '찾는 중…' : found ? '다시 찾기' : '휴대폰 찾기'}</Btn>
      <details className="min-w-0">
        <summary className="cursor-pointer py-1 font-medium">Wi-Fi 무선 디버깅</summary>
        <p className="my-2 text-muted-foreground">Android 11 이상에서 PC와 같은 Wi-Fi에 연결한다. 처음에는 개발자 옵션 → 무선 디버깅 → 페어링 코드로 기기 페어링을 연다.</p>
        <form className="flex flex-col gap-2" onSubmit={e => { e.preventDefault(); void look('pair') }}>
          <label>페어링 주소 IP:포트
            <input className={field} value={pairAddress} onChange={e => setPairAddress(e.target.value)}
              autoComplete="off" spellCheck={false} placeholder="192.168.1.50:37145" required />
          </label>
          <label>페어링 코드 6자리
            <input className={field} type="password" inputMode="numeric" autoComplete="one-time-code" maxLength={6}
              value={code} onChange={e => setCode(e.target.value)} pattern="[0-9]{6}" required />
          </label>
          <Btn type="submit" className="self-start" disabled={disabled || !pairAddress.trim() || !/^[0-9]{6}$/.test(code)}>
            {pending === 'pair' ? '페어링 중…' : '페어링'}
          </Btn>
        </form>
        <form className="mt-4 flex flex-col gap-2" onSubmit={e => { e.preventDefault(); void look('connect') }}>
          <p className="text-muted-foreground">페어링한 뒤에는 무선 디버깅 첫 화면의 IP 주소와 포트를 쓴다. 페어링할 때와 포트가 다르다.</p>
          <label>연결 주소 IP:포트
            <input className={field} value={address} onChange={e => setAddress(e.target.value)}
              autoComplete="off" spellCheck={false} placeholder="192.168.1.50:41221" required />
          </label>
          <Btn type="submit" className="self-start" disabled={disabled || !address.trim()}>
            {pending === 'connect' ? '연결 중…' : '연결'}
          </Btn>
        </form>
      </details>
      {notice && <p role="status">{notice}</p>}
      <Fault text={fault} />
      {found && !found.devices.length && (
        <p className="text-muted-foreground">휴대폰이 보이지 않는다. Wi-Fi로 연결했다면 무선 디버깅 화면의 연결 주소를 다시 확인한다.
          USB로 연결했다면 디버깅을 허용하고 휴대폰을 사용 중인 다른 ADB 서버를 닫은 뒤 다시 찾는다.</p>
      )}
      {!!found?.devices.length && (
        <fieldset className="flex flex-col gap-1.5">
          <legend className="sr-only">검사할 휴대폰</legend>
          {found.devices.map((d) => (
            <label key={d.serial} className={cn('flex items-baseline gap-2.5 rounded-md border border-border px-3 py-2.5',
              d.state !== 'device' && 'text-muted-foreground')}>
              <input type="radio" name="phone" value={d.serial} checked={serial === d.serial} disabled={d.state !== 'device'}
                onChange={() => setSerial(d.serial)} />
              <span className="flex min-w-0 flex-col">
                <span>{d.model || '이름 없는 기기'} <span className="rounded bg-secondary px-1.5 py-0.5 text-xs">
                  {d.transport === 'wifi' ? 'Wi-Fi' : 'USB'}</span></span>
                <span className="break-all font-mono text-[12px] text-faint">{d.serial}</span>
                {d.state === 'unauthorized' && <span className="text-[12.5px]">휴대폰 화면에서 디버깅을 허용한다</span>}
                {d.state !== 'device' && d.state !== 'unauthorized' && <span className="text-[12.5px]">{d.state}</span>}
              </span>
            </label>
          ))}
        </fieldset>
      )}
      <label className="flex items-baseline gap-2.5">
        <input type="checkbox" checked={keep} onChange={(e) => setKeep(e.target.checked)} />
        <span>통과하면 앱을 휴대폰에 남긴다</span>
      </label>
      <Decide>
        <Btn tone="wait" className={GO} disabled={disabled || !ready.some((d) => d.serial === serial)}
          onClick={() => void act(() => api.phone(repo, serial, keep))}>이 휴대폰에서 검사</Btn>
        <Btn className={GO} disabled={disabled}
          onClick={() => void act(() => api.phone(repo, '', false, true))}>휴대폰 대신 에뮬레이터로 검사</Btn>
      </Decide>
    </>}>
      <div className="flex max-w-[44rem] flex-col gap-4 px-10 py-6 max-[1500px]:px-7 max-[560px]:px-4">
        <p>에뮬레이터 검사를 통과한 앱을 실제 휴대폰에서 한 번 더 본다. 개발자 옵션에서 USB 디버깅을 켜고 케이블로 연결하거나,
          Android 11 이상에서 Wi-Fi 무선 디버깅으로 연결한다. 검사하는 동안 휴대폰은 잠금을 풀고 화면을 켜 둔다.</p>
        <p className="text-muted-foreground">이 실행만의 패키지 이름으로 설치하고, 모든 화면과 시나리오, 첫 화면의 프레임 시간과 메모리를 잰
          뒤 지운다. 고른 휴대폰 말고는 아무 기기에도 명령을 보내지 않고, 다른 앱이나 데이터는 건드리지 않는다.</p>
        {round?.detail && <p role="alert" className="rounded-md bg-wait/10 px-3 py-2">{round.detail}</p>}
        {high.length > 0 && (
          <section aria-label="지난 휴대폰 회차" className="flex flex-col gap-2">
            <Title><span>지난 회차에서 고친 것</span><span className="font-mono">{high.length}</span></Title>
            <ul className="flex flex-col gap-1.5">
              {high.map((f, i) => <li key={i}><span className="font-mono text-[12px] text-faint">{f.screen} {f.state}</span> {f.what}</li>)}
            </ul>
          </section>
        )}
      </div>
    </Split>
  )
}

/** The stack's parts as S2 asks them (`oneshot_profile.PARTS`, `ANDROID_PARTS`). */
const PART: Record<string, string> = {
  backend: '백엔드', frontend: '화면', styling: '스타일', data_store: '저장소', tests: '테스트', deploy: '배포',
}
const ANDROID_PART: Record<string, string> = {
  language: '언어', ui: '화면', core: '핵심 로직', data_store: '저장소', tests: '테스트', build: '빌드',
}
/** Several kinds' parts (`oneshot_profile.SHARED_PARTS`, `OWN_PARTS`): the shared ones, then `<kind>.<part>`. */
const OWN_PARTS: Record<string, string[]> = {
  webapp: ['backend', 'frontend', 'styling', 'deploy'], android: ['ui', 'build'], desktop: ['ui', 'build'],
}
const partsOf = (kinds: string[], android: boolean): [string, string][] => kinds.length > 1
  ? [...['core', 'data_store', 'tests'].map((p): [string, string] => [p, ANDROID_PART[p]]),
     ...kinds.flatMap((k) => (OWN_PARTS[k] ?? []).map((p): [string, string] =>
       [`${k}.${p}`, `${kindLabel(k)} ${PART[p] ?? ANDROID_PART[p] ?? p}`]))]
  : Object.entries(android ? ANDROID_PART : PART)

/** The S2 conversation filling the height with its answer box held at the bottom, beside the requirements and
 *  the stack it has gathered so far. */
function Conversation({ talk, requirements, stack, android, kinds, halt, busy, send, confirm }: {
  talk: Talk[]; requirements: NonNullable<SpecView['requirements']>; stack: NonNullable<SpecView['oneshot']['stack']>
  android: boolean; kinds: string[]; halt: ReactNode; busy: boolean; send: (text: string) => Promise<boolean>
  confirm: (part: string, choice: string, tools: Tool[]) => Promise<boolean>
}) {
  const parts = partsOf(kinds, android)
  const [text, setText] = useState('')
  const thread = useRef<HTMLDivElement>(null)
  useEffect(() => { thread.current?.scrollTo({ top: thread.current.scrollHeight }) }, [talk.length])
  // Cleared only once the server took it, and only if nothing new was typed meanwhile.
  const submit = async (sent: string) => { if (await send(sent)) setText((now) => (now === sent ? '' : now)) }
  const open = stack.filter((s) => s.status !== 'confirmed').length
  // A question still waits for its answer: the build's own button is never taken as that answer.
  const asking = talk.at(-1)?.role === 'agent' && !!talk.at(-1)?.choices
  return (
    <Split label="요구 대화" sideLabel="모인 요구" side={<>
      <Title><span>모인 요구</span><span className="font-mono">{requirements.length}</span></Title>
      {requirements.length ? (
        <ol className="flex flex-col">
          {requirements.map((r) => (
            <li key={r.id} className="grid grid-cols-[2.5rem_minmax(0,1fr)] gap-2 border-b border-border py-2.5 last:border-b-0">
              <span className="font-mono text-[12px] text-faint">{r.id}</span>
              <span>{r.text}{r.kinds && kinds.length > 1 && (
                <span className="ml-1.5 text-[12px] text-muted-foreground">— {r.kinds.map(kindLabel).join(' · ')}만</span>)}</span>
            </li>
          ))}
        </ol>
      ) : <p className="text-muted-foreground">아직 없다. 질문에 답하면 여기에 쌓인다.</p>}
      <Title><span>스택</span><span className="font-mono">{open ? `${open}개 남음` : ''}</span></Title>
      <dl className="grid grid-cols-[minmax(5rem,max-content)_minmax(0,1fr)] gap-x-3 gap-y-2 pb-6">
        {parts.map(([p, label]) => {
          const s = stack.find((x) => x.part === p)
          return [
            <dt key={`${p}-t`} className="text-muted-foreground">{label}</dt>,
            <dd key={`${p}-d`} title={s?.why} className={cn(!s || s.status !== 'confirmed' ? 'text-faint' : '')}>
              {/* The choice as stored, spaces and line breaks kept: a PC app's build is confirmed exactly as shown. */}
              {s ? <><span className="whitespace-pre-wrap break-words">{s.choice}</span>{s.status === 'confirmed' ? '' : ' (아직 묻는 중)'}</>
                : '아직 안 정함'}
              {/* A PC app's build names the tools the owner confirms with it, each with how CI gets it. Only its own
                  button confirms it, exactly as shown (`oneshot_spec.confirm_build`). */}
              {/* Each setup as stored: spaces and line breaks kept, so two setups never look alike. */}
              {s?.tools && <ul aria-label="도구" className="mt-1 flex flex-col gap-0.5 text-[12px] text-muted-foreground">
                {s.tools.map((t) => <li key={t.name} className="whitespace-pre-wrap break-all font-mono">{toolText(t)}</li>)}
              </ul>}
              {s?.tools && s.status !== 'confirmed' && (asking
                ? <span className="mt-1.5 block text-[12px] text-muted-foreground">질문에 먼저 답하면 확정할 수 있다</span>
                : <Btn className="mt-1.5" disabled={busy} onClick={() => void confirm(s.part, s.choice, s.tools!)}>이 빌드와 도구로 확정</Btn>
              )}
            </dd>,
          ]
        })}
      </dl>
      <p className="pb-6 text-[12.5px] text-muted-foreground">스택이 다 정해지고 물을 것이 없으면 대화가 끝나고 {android || kinds.length > 1 ? '핵심 설계' : '백엔드 설계'}로 넘어간다.</p>
    </>}>
      <div className="flex min-h-0 flex-1 flex-col max-[1100px]:min-h-[34rem]">
        <div ref={thread} className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-10 py-5 max-[1500px]:px-7 max-[560px]:px-4">
          {halt}
          {talk.map((t, i) => (
            <div key={i} className={cn('flex max-w-[44rem] flex-col gap-1', t.role === 'owner' && 'items-end self-end', t.choices && 'max-w-[60rem]')}>
              <span className="text-[12px] text-faint">{t.role === 'agent' ? '에이전트' : '나'}</span>
              <div className={cn('whitespace-pre-wrap rounded-xl px-4 py-3', t.role === 'agent' ? 'border border-border bg-card' : 'bg-secondary')}>
                {t.text}
                {/* The question itself rides in `choices`, cut from the text: only the last turn's can be answered. */}
                {t.choices && <Choices value={t.choices} korean={false} busy={busy || i !== talk.length - 1} onSay={(a) => void send(a)} />}
              </div>
            </div>
          ))}
          {busy && !halt && <p role="status" className="text-muted-foreground">에이전트가 답을 쓰는 중…</p>}
        </div>
        <form className="flex shrink-0 items-end gap-3 border-t border-border bg-card px-10 py-3.5 max-[1500px]:px-7 max-[560px]:px-4"
          onSubmit={(e) => { e.preventDefault(); void submit(text) }}>
          <textarea aria-label="답" value={text} onChange={(e) => setText(e.target.value)} rows={2}
            placeholder="질문에 답하거나 요구를 더 적는다"
            className="flex-1 rounded-md border border-input bg-background px-3 py-2 text-foreground max-[560px]:text-base" />
          <Btn type="submit" tone="primary" disabled={busy || !text.trim()}>보내기</Btn>
        </form>
      </div>
    </Split>
  )
}

// -- The gate sheet ---------------------------------------------------------------------

/** The sheet's Markdown split at its `<details>` blocks: `[text, null]` is shown, `[text, summary]` folds. */
/** One spelling of a Windows path: the feed and the spec may write the same folder with other slashes or case. */
const same = (path: string) => path.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase()

function parts(text: string): [string, string | null][] {
  const out: [string, string | null][] = []
  const fold = /<details><summary>([\s\S]*?)<\/summary>([\s\S]*?)<\/details>/g
  let at = 0
  for (const m of text.matchAll(fold)) {
    out.push([text.slice(at, m.index), null], [m[2], m[1]])
    at = m.index + m[0].length
  }
  out.push([text.slice(at), null])
  return out.filter(([t]) => t.trim())
}
const named = (text: string, id: string) => new RegExp(`(^|[^\\w-])${id}(?![\\w-])`).test(text)

function Mermaid({ code }: { code: string }) {
  const [svg, setSvg] = useState('')
  const id = `sheet${useId().replace(/[^\w]/g, '')}`
  useEffect(() => {
    let live = true
    import('mermaid').then(async ({ default: mermaid }) => {
      mermaid.initialize({ startOnLoad: false, securityLevel: 'strict', theme: 'base', htmlLabels: false })
      const result = await mermaid.render(id, code)
      if (live) setSvg(result.svg)
    }).catch(() => live && setSvg(''))
    return () => { live = false }
  }, [code, id])
  return svg ? <div className="overflow-x-auto" dangerouslySetInnerHTML={{ __html: svg }} /> : <pre><code>{code}</code></pre>
}

function Md({ text, zoom }: { text: string; zoom: (src: string) => void }) {
  // Made once: a new `img` each render is a new component, which replaces the thumbnail holding the focus.
  const components = useMemo<Components>(() => ({
        img: function Thumb({ src, alt }) {
          const image = <img src={String(src)} alt={alt ?? ''} loading="lazy" className="max-h-64 rounded border border-border" />
          // Inside a link it is the link's content: a zoom button there would be a second control in the anchor.
          return useContext(InLink) ? image : (
            <button type="button" className="inline-block" onClick={() => zoom(String(src))} title="크게 본다">{image}</button>
          )
        },
        // Every attribute the default anchor had (a footnote's id and label too), with `InLink` around its text.
        a: ({ node: _node, children, ...attributes }) => <a {...attributes}><InLink.Provider value>{children}</InLink.Provider></a>,
        table: ({ children }) => <div className="overflow-x-auto"><table>{children}</table></div>,
        code: ({ className, children }) => className === 'language-mermaid'
          ? <Mermaid code={String(children ?? '').replace(/\n$/, '')} /> : <code className={className}>{children}</code>,
      }), [zoom])
  return (
    <div className="prose-answer">
      <Markdown remarkPlugins={[remarkGfm]} components={components}>{text}</Markdown>
    </div>
  )
}

/** The brief's sections before its confirmation lines; the rest follow them (`oneshot_brief.SECTIONS`). */
const BEFORE_LINES = ['한 줄', '쓰는 장면', '물어보신 것', '돌아가는 순서', '화면', '기능이 놓인 자리']
const FULL_SHEET = '전체 설계 시트'

export function Sheet({ gate, text, items, state, busy, submit, palettes, reopen, brief, slices, merge }: {
  gate: 'r1' | 'r2' | 'r3'; text: string; items: string[]; state: Gate; busy: boolean
  slices?: SlicePlan[]; merge?: boolean
  submit: (body: object) => Promise<unknown>; palettes?: Palette[]; reopen?: () => Promise<unknown>; brief?: Brief
}) {
  const [decisions, setDecisions] = useState<Record<string, Decision>>(state.decisions)
  const [answers, setLines] = useState<Record<string, Decision>>({})
  const [sliceMerge, setSliceMerge] = useState(merge)
  const needMerge = gate === 'r1' && sliceMerge === undefined
  // The brief checks this line too, but it covers no sheet items. Only the separate boolean grants permission.
  const lines = gate === 'r1' && brief?.lines?.slice_merge && !needMerge
    ? { ...answers, slice_merge: sliceMerge ? { approve: true } : { edit: '직접 머지' } } : answers
  // An edit saved before a redesign turn that failed is still the owner's: sent again until they change it.
  const [touched, setTouched] = useState<string[]>(() => items.filter((i) => !!state.decisions[i]?.edit?.trim()))
  const [palette, setPalette] = useState(state.palette ?? '')
  const [opened, setOpened] = useState<string[]>([])
  const [zoom, setZoom] = useState('')
  const since = useRef(0)
  useEffect(() => { since.current = Date.now() }, [])
  const sections = parts(text)
  const shown = sections.filter(([, s]) => s === null).map(([t]) => t).join('\n')
  // An item the shown text names sits with it; the rest belong to the folded sections.
  const folded = items.filter((i) => !named(shown, i))
  // On a brief, each confirmation line is decided and every other item is approved with it, unless the owner
  // decided it on the full sheet below: only those items are sent, each still needing a valid decision.
  const keys = brief?.lines ? Object.keys(brief.lines) : null
  const undecided = keys
    ? [...keys.filter((k) => !decided(lines[k])), ...touched.filter((i) => !decided(decisions[i]))]
    : items.filter((i) => !decided(decisions[i]))
  const needPalette = !!palettes?.length && !palette
  const set = (id: string, d: Decision) => {
    setDecisions((all) => ({ ...all, [id]: d }))
    setTouched((t) => (t.includes(id) ? t : [...t, id]))
  }
  const approveAll = (ids: string[]) => ids.forEach((i) => set(i, { approve: true }))
  const reading = () => ({ seconds: (Date.now() - since.current) / 1000, opened })
  const open = (name: string) => setOpened((o) => (o.includes(name) ? o : [...o, name]))
  const fullSheet = sections.map(([t, summary], n) => summary === null ? <Md key={n} text={t} zoom={setZoom} /> : (
    <details key={n} className="my-3 rounded-md border border-border px-4 py-2"
      onToggle={(e) => { if ((e.target as HTMLDetailsElement).open) open(summary) }}>
      <summary className="cursor-pointer font-semibold">{summary}</summary>
      <Md text={t} zoom={setZoom} />
    </details>
  ))
  const sheetItems = <>
    <Items title="펼쳐진 항목" ids={items.filter((i) => !folded.includes(i))} decisions={decisions} marks={state.marks} set={set} />
    {folded.length > 0 && (
      <Items title="접힌 부분의 항목" ids={folded} decisions={decisions} marks={state.marks} set={set}
        approveAll={() => approveAll(folded)} />
    )}
  </>
  const picker = gate === 'r1' ? (
    <fieldset disabled={busy} className="flex flex-wrap gap-x-5 gap-y-2">
      <legend className="mb-2 font-semibold">백엔드 조각 머지 방식</legend>
      <p className="basis-full text-[13px] text-muted-foreground">
        자동 머지를 허용하면 이 실행의 백엔드 조각과 수정 PR만 리뷰와 검사를 통과한 뒤 main에 합칩니다.
        일반 리뷰 루프와 마지막 화면 PR은 직접 머지합니다.
      </p>
      {[true, false].map(value => (
        <label key={String(value)} className="flex cursor-pointer items-center gap-2 py-1">
          <input type="radio" name="slice_merge" checked={sliceMerge === value} onChange={() => setSliceMerge(value)} />
          {value ? '자동 머지 허용' : '직접 머지'}
        </label>
      ))}
    </fieldset>
  ) : palettes && palettes.length > 0 && (
    <fieldset className="flex flex-col gap-2">
      <legend className="mb-2 font-semibold">색 배합 하나</legend>
      {palettes.map((p) => (
        <label key={p.id} className={cn('flex cursor-pointer items-center gap-2 rounded-md border px-3 py-2', palette === p.id ? 'border-primary' : 'border-border')}>
          <input type="radio" name="palette" value={p.id} checked={palette === p.id} onChange={() => setPalette(p.id)} />
          {Object.values(p.colors).map((c) => <span key={c} className="size-4 rounded-sm border border-border" style={{ background: c }} />)}
          <span className="font-mono text-[12px]">{p.id}</span> {p.name}
        </label>
      ))}
    </fieldset>
  )
  const reopener = reopen && (
    <Btn disabled={busy} onClick={() => void reopen()} title="기능의 자리가 틀렸다: 화면 설계를 버리고 기능 보드로 돌아간다">기능 보드 다시 열기</Btn>
  )

  if (keys && brief) {
    // Every item no line covers is approved with the brief: none at R2, where each screen has its line.
    const covered = new Set(Object.values(brief.lines ?? {}).flat())
    const others = items.filter((i) => !covered.has(i)).length
    const ready = needMerge ? '머지 방식을 선택하세요' : undecided.length ? `정하지 않은 것 ${undecided.length}개` : needPalette ? '색 배합을 골라라'
      : others ? `제출하면 나머지 항목 ${others}개는 요약대로 승인한다` : '모두 정했다'
    // The pictures the server gives a line or a section (R2's screens, R3's findings and its before and after).
    const shots = (key: string) => !!brief.pictures?.[key]?.length && (
      <span className="mt-1.5 flex flex-wrap gap-2">
        {brief.pictures[key].map((src, n) => (
          <button key={`${src}-${n}`} type="button" onClick={() => setZoom(src)} title="크게 본다">
            <img src={src} alt={brief.pictures![key].length > 1 ? `${key} 사진 ${n + 1}` : `${key} 화면`} loading="lazy"
              className="max-h-64 rounded border border-border" />
          </button>
        ))}
      </span>
    )
    const said = (names: string[]) => brief.sections?.filter((s) => names.includes(s.name)).map((s) => (
      <section key={s.name} aria-label={s.name} className="flex flex-col gap-1.5">
        <h3 className="font-heading text-[15px] font-semibold">{s.name}</h3>
        <p className="whitespace-pre-wrap">{s.text}</p>
        {shots(s.name)}
      </section>
    ))
    const after = brief.sections?.map((s) => s.name).filter((n) => !BEFORE_LINES.includes(n)) ?? []
    return (
      <Split label={`${gate.toUpperCase()} 요약`} sideLabel="결정" side={<>
        {picker}
        <Title><span>확인해 주세요</span><span className="font-mono">{keys.length - keys.filter((k) => !decided(lines[k])).length}/{keys.length}</span></Title>
        {brief.confirm?.filter(c => gate !== 'r1' || c.key !== 'slice_merge').map((c) => (
          <Item key={c.key} id={c.key} text={c.text} line d={lines[c.key]}
            set={(id, d) => setLines((all) => ({ ...all, [id]: d }))} />
        ))}
        {!keys.length && <p className="text-muted-foreground">따로 확인할 줄이 없다.</p>}
        <details className="flex flex-col gap-2" onToggle={(e) => { if ((e.target as HTMLDetailsElement).open) open('전체 시트의 항목') }}>
          <summary className="cursor-pointer text-muted-foreground">전체 시트의 항목 {items.length}개 — 하나씩 고칠 수도 있다</summary>
          <div className="flex flex-col gap-3 pt-2">{sheetItems}</div>
        </details>
        <Decide>
          <span role="status" className="text-muted-foreground">{ready}</span>
          <div className="flex flex-wrap justify-end gap-2">
            {reopener}
            <Btn tone="wait" className={GO} disabled={busy || undecided.length > 0 || needPalette || needMerge}
              onClick={() => void submit({ decisions: clean(decisions, touched), lines: clean(lines, keys), rest: true,
                slice_merge: sliceMerge, palette: palette || undefined, reading: reading() })}>
              요약대로 제출
            </Btn>
          </div>
        </Decide>
      </>}>
        <div className="flex w-full max-w-[60rem] flex-col gap-5 px-10 py-6 max-[1500px]:px-7 max-[560px]:px-4">
          {said(BEFORE_LINES)}
          {!!slices?.length && slicePlan(slices, open)}
          {keys.length > 0 && (
            <section aria-label="확인해 주세요 줄" className="flex flex-col gap-1.5 rounded-md bg-wait/10 px-4 py-3">
              <h3 className="font-heading text-[15px] font-semibold">확인해 주세요</h3>
              <ul className="flex list-disc flex-col gap-1 pl-5">
                {brief.confirm?.map((c) => (
                  <li key={c.key}>{c.text} <span className="font-mono text-[12px] text-faint">({c.key})</span>
                    {shots(c.key)}
                  </li>
                ))}
              </ul>
              <p className="text-[12.5px] text-muted-foreground">에이전트가 혼자 정한 것이다. 오른쪽에서 한 줄씩 승인하거나 고친다.</p>
            </section>
          )}
          {said(after)}
          <details className="rounded-md border border-border px-4 py-2" onToggle={(e) => { if ((e.target as HTMLDetailsElement).open) open(FULL_SHEET) }}>
            <summary className="cursor-pointer font-semibold">{FULL_SHEET}</summary>
            {fullSheet}
          </details>
        </div>
        {zoom && <Zoom src={zoom} close={() => setZoom('')} />}
      </Split>
    )
  }

  // The sheet reads wide on the left; every decision on it sits beside, with [제출] held at the bottom.
  return (
    <Split label={`${gate.toUpperCase()} 시트`} sideLabel="결정" side={<>
      <Title><span>결정</span><span className="font-mono">{items.length - undecided.length}/{items.length}</span></Title>
      {picker}
      {sheetItems}
      <Decide>
        <span role="status" className="text-muted-foreground">
          {undecided.length ? `정하지 않은 항목 ${undecided.length}개` : needMerge ? '머지 방식을 선택하세요' : needPalette ? '색 배합을 골라라' : '모두 정했다'}
        </span>
        <div className="flex flex-wrap justify-end gap-2">
          {reopener}
          <Btn tone="wait" className={GO} disabled={busy || undecided.length > 0 || needPalette || needMerge}
            onClick={() => void submit({ decisions: clean(decisions, items), palette: palette || undefined,
              slice_merge: sliceMerge, reading: reading() })}>
            제출
          </Btn>
        </div>
      </Decide>
    </>}>
      <div className="w-full max-w-[60rem] px-10 py-6 max-[1500px]:px-7 max-[560px]:px-4">
        {brief?.failed && <p role="status" className="mb-4 rounded-md bg-wait/10 px-3 py-2">요약을 쓰지 못해 전체 시트로 정한다 — {brief.failed}</p>}
        {fullSheet}
      </div>
      {zoom && <Zoom src={zoom} close={() => setZoom('')} />}
    </Split>
  )
}

const decided = (d?: Decision) => !!d && (d.approve === true || !!d.edit?.trim())
const clean = (all: Record<string, Decision>, items: string[]) =>
  Object.fromEntries(items.map((i) => [i, all[i]?.edit?.trim() ? { edit: all[i].edit!.trim() } : { approve: true }]))

function Items({ title, ids, decisions, marks, set, approveAll }: {
  title: string; ids: string[]; decisions: Record<string, Decision>; marks?: Record<string, string>
  set: (id: string, d: Decision) => void; approveAll?: () => void
}) {
  // What needs a decision again comes first and open; what stays approved sits collapsed below. The split is
  // the sheet's as it opened (each round mounts its own), so deciding an item here never folds it away mid-edit.
  const [again] = useState(() => ids.filter((i) => !decided(decisions[i]) || marks?.[i]))
  if (!ids.length) return null
  const settled = ids.filter((i) => !again.includes(i))
  return (
    <section aria-label={title} className="flex flex-col gap-1.5">
      <div className="flex items-center justify-between gap-2">
        <h4 className="font-semibold">{title}</h4>
        {approveAll && <Btn tone="ghost" onClick={approveAll}>모두 승인 ({ids.length})</Btn>}
      </div>
      {again.map((i) => <Item key={i} id={i} d={decisions[i]} mark={marks?.[i]} set={set} />)}
      {settled.length > 0 && (
        <details>
          <summary className="cursor-pointer text-muted-foreground">승인한 항목 {settled.length}개</summary>
          {settled.map((i) => <Item key={i} id={i} d={decisions[i]} set={set} />)}
        </details>
      )}
    </section>
  )
}

/** One decision: an item of the sheet, or with `line` one of the brief's confirmation lines and its `text`. */
function Item({ id, d, mark, set, text, line }: {
  id: string; d?: Decision; mark?: string; set: (id: string, d: Decision) => void; text?: string; line?: boolean
}) {
  const editing = d?.edit !== undefined
  const name = line ? `확인 줄 ${id}` : id
  return (
    <div className="flex flex-col gap-1.5 rounded-md border border-border bg-background px-3 py-2"
      {...(line ? { 'data-line': id } : { 'data-item': id })}>
      <div className="flex items-center gap-2">
        <span className="font-mono">{id}</span>
        {mark && <span className="rounded bg-wait/15 px-1 text-[11px] text-wait">다시 볼 것</span>}
        <span className="flex-1" />
        <Btn tone={d?.approve ? 'primary' : 'plain'} aria-pressed={!!d?.approve} aria-label={`${name} 승인`}
          onClick={() => set(id, { approve: true })}>승인</Btn>
        <Btn tone={editing ? 'wait' : 'plain'} aria-pressed={editing} aria-label={`${name} 고침`}
          onClick={() => set(id, { edit: d?.edit ?? '' })}>고침</Btn>
      </div>
      {text && <p>{text}</p>}
      {editing && (
        <textarea aria-label={`${name} 고칠 내용`} value={d?.edit ?? ''} rows={2} onChange={(e) => set(id, { edit: e.target.value })}
          className="rounded-md border border-input bg-background px-2 py-1 text-foreground" />
      )}
    </div>
  )
}

// -- The finished run -------------------------------------------------------------------

const GATE_NAMES: Record<string, string> = { r1: 'R1 백엔드 설계', r2: 'R2 화면 설계', r3: 'R3 완성 화면' }

/** The one summary a finished run keeps: what was asked, each review and how it was read, what it cost. */
function Finished({ summary }: { summary: RunSummary }) {
  const s = summary.spend
  const hours = ((s.seconds ?? 0) / 3600).toFixed(1)
  return (
    <Top wide>
      <section aria-label="실행 요약" className="flex max-w-[72rem] flex-col gap-6">
        <dl className="grid grid-cols-4 gap-px overflow-hidden rounded-xl border border-border bg-border max-[1100px]:grid-cols-2">
          {([
            ['풀 리퀘스트', summary.pr
              ? <a key="pr" href={summary.pr.url} target="_blank" rel="noreferrer" className="underline underline-offset-4">#{summary.pr.number}</a> : '없음'],
            ['걸린 시간', `${hours}시간`],
            [`에이전트 API (평가 턴 포함${s.legacy_usd ? ', 이전 비용 제외' : ''})`, s.measured_usd == null && s.unknown
              ? '구분 불가' : `$${(s.measured_usd ?? s.usd ?? 0).toFixed(2)}`],
            ['턴', String(s.calls ?? 0)],
          ] as [string, ReactNode][]).map(([k, v]) => (
            <div key={k} className="flex flex-col-reverse gap-1 bg-card px-[18px] py-4">
              <dt className="text-[12.5px] text-faint">{k}</dt>
              <dd className="font-heading text-[26px] font-semibold tabular-nums">{v}</dd>
            </div>
          ))}
        </dl>
        <Calls calls={summary.calls ?? []} ci={!!summary.ci} />
        {([['디버그 APK', '디버그 APK 를', summary.apk], ['PC 앱 설치 파일', 'PC 앱 설치 파일을', summary.installer]] as const).map(([label, object, asset]) => asset && (asset.url
          ? <p key={label}>{label}: <a href={asset.url} target="_blank" rel="noreferrer" className="underline underline-offset-4">{asset.name}</a> — 초안 프리릴리스</p>
          : <p key={label} className="text-faint">{object} Release 에 올리지 못했다 — {asset.error}</p>))}
        <div className="overflow-x-auto">
          <table className="w-full text-left [&_td]:border-t [&_td]:border-border [&_td]:py-2.5 [&_td]:pr-6 [&_th]:pb-2 [&_th]:pr-6">
            <thead><tr className="text-[12.5px] text-faint"><th>검토</th><th>회차</th><th>고친 항목</th><th>읽은 시간</th><th>펼친 부분</th></tr></thead>
            <tbody className="tabular-nums">
              {summary.gates.map((g) => (
                <tr key={g.gate}>
                  <td>{GATE_NAMES[g.gate] ?? g.gate}</td><td>{g.rounds}</td><td>{g.edited.length}</td>
                  <td>{Math.round(g.reading.reduce((n, r) => n + (r.seconds ?? 0), 0) / 60)}분</td>
                  <td>{[...new Set(g.reading.flatMap((r) => r.opened))].join(', ') || '없음'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="text-[12.5px] text-muted-foreground">화면 찍기 {summary.looks}회 · 화면 비평 {summary.critiques}회</p>
      </section>
    </Top>
  )
}
