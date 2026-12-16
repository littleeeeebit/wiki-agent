import { Inbox, CalendarDays, History, Map as MapIcon, Network, BookOpen, PanelsTopLeft, Layers, ListPlus, RotateCcw } from 'lucide-react'
import { desktopHost } from '@/lib/host'
import { useMobileLayout } from '@/lib/mobile'
import { useEffect, useState } from 'react'
import type { MouseEvent, ReactNode } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { AppWindow, FolderGit2, Plus, Settings as Gear } from 'lucide-react'
import { Btn, Modal } from '@/components/Modal'
import { Picker } from '@/components/Toolbar'
import type { Item } from '@/components/Toolbar'
import type { Channel, Intake, LoopRow, Options, Pr } from '@/lib/api'
import { Entrances, MainStatus, RAIL_GROUPS, railGroup } from '@/components/Maintenance'
import type { Elsewhere, Phase, Task } from '@/lib/tasks'
import { cn } from '@/lib/utils'
import { ModeSwitch } from '@/components/OneshotWindow'
import { ProviderUsage } from '@/components/ProviderUsage'
import { UpdateCard } from '@/components/UpdateCard'

/** What the middle pane shows. */
export type View = 'chat' | 'map' | 'architecture' | 'suite' | 'projects' | 'plan'

type Props = {
  channels: Channel[]
  focus: string
  onFocus: (id: string) => void
  themeControl: ReactNode
  repo: string
  options: Options | null
  projectBusy: boolean
  view: View | null
  tasks: Task[]
  others: Elsewhere[]
  selected: string
  prs: Pr[]
  loops: LoopRow[]
  onProject: (repo: string) => void
  onView: (view: View) => void
  onSelect: (key: string, review?: boolean) => void
  onLoop: (prs: number[], environment: 'local' | 'claude-cloud' | 'external', repo: string) => Promise<void>
  onSettings: () => void
  onNew: () => void
  /** Delete a worktree even while it runs: what runs is stopped first. */
  onRemove: (path: string) => void
  /** The maintenance app's window: its two entrances, its tasks by stage, and where main stands. */
  maintenance?: boolean
  onIntake?: (kind: Intake) => void
}

type Target = { path: string; name: string; shared: boolean }

const DOT: Record<Phase, string> = {
  draft: 'bg-st-draft', work: 'bg-st-work', review: 'bg-st-review', ready: 'bg-st-ready',
  queued: 'bg-st-queued', stop: 'bg-st-stop', done: 'bg-border', none: 'bg-border',
}
const WIDE = 'rail-expanded'
const newWindow = () => void invoke('new_window').catch((err) => window.alert(String(err)))

export function NewWindowButton() {
  return desktopHost && (
    <button type="button" aria-label="새 창" title="새 창 — 다른 프로젝트를 나란히 본다" onClick={newWindow}
      className="new-window grid size-7 place-items-center rounded-md text-muted-foreground hover:bg-sidebar-accent hover:text-foreground">
      <AppWindow className="size-4" />
    </button>
  )
}

/** The project, the window's settings and review loop, and the project's
 *  tasks in the order a person reads them: what they have to do, what runs,
 *  what waits to be started. Finished work is not shown at all. */
export function TaskRail(props: Props) {
  const desktop = useMobileLayout() === 'desktop'
  const { repo, options, view, tasks, selected, prs } = props
  const [fault, setFault] = useState('')
  const [looping, setLooping] = useState(false)
  const [features, setFeatures] = useState(false)
  const names = new Set([repo, ...props.others.map(t => t.repo), ...(options?.projects.map(p => p.id) ?? [])])
  const destination = (id: View, label: string, Icon: typeof CalendarDays) =>
    <button aria-label={label} aria-current={view === id ? 'page' : undefined} onClick={() => props.onView(view === id ? 'chat' : id)}>
      <Icon size={19} />{label}
    </button>
  const focus = (id: string, Icon: typeof CalendarDays) => {
    const channel = props.channels.find(c => c.id === id)
    return channel && <button aria-pressed={view === 'chat' && props.focus === id}
      title={channel.blurb} onClick={() => props.onFocus(id)}>
      <Icon size={19} />{channel.label}{channel.live && <span className="text-primary" aria-label="진행 중">●</span>}
    </button>
  }
  const [environment, setEnvironment] = useState<'local' | 'claude-cloud' | 'external'>('local')
  // A choice belongs to the project it was made in. When the window follows
  // another project the modal is gone with it: the same numbers there are
  // other pull requests, and [시작] would loop them.
  const [choice, setChoice] = useState<{ repo: string; numbers: number[] } | null>(null)
  const picking = choice?.repo === repo ? choice.numbers : null
  const setPicking = (next: number[] | null | ((now: number[] | null) => number[])) =>
    setChoice((was) => {
      const now = was?.repo === repo ? was.numbers : null
      const numbers = typeof next === 'function' ? next(now) : next
      return numbers ? { repo, numbers } : null
    })
  const pickable = prs.filter((p) => p.pickable)
  // Right-click on a task with a worktree: a menu at the pointer, then a confirm.
  const [menu, setMenu] = useState<(Target & { x: number; y: number }) | null>(null)
  const [doomed, setDoomed] = useState<Target | null>(null)
  useEffect(() => {
    if (!menu) return
    const close = () => setMenu(null)
    const esc = (e: KeyboardEvent) => e.key === 'Escape' && close()
    window.addEventListener('click', close)
    window.addEventListener('blur', close)
    window.addEventListener('keydown', esc)
    return () => {
      window.removeEventListener('click', close)
      window.removeEventListener('blur', close)
      window.removeEventListener('keydown', esc)
    }
  }, [menu])
  const onMenu = (t: Task) => (t.spec || (t.path && !t.row?.primary) ? (e: MouseEvent) => {
    e.preventDefault()
    setMenu({ path: t.spec ? `spec:${t.spec.id}` : t.path!, name: t.name,
      shared: !t.path || t.spec?.workspace_mode === 'branch' || !!t.row?.primary, x: e.clientX, y: e.clientY })
  } : undefined)

  // The current project's state when the wiki is not wholly attached: the
  // rail says so and offers [연결] right there.
  const state = options?.projects.find((p) => p.id === repo)?.state
  const unwired = state && state !== '연결 완료' ? state : ''

  async function loop(numbers: number[]) {
    setFault('')
    setLooping(true)
    try {
      await props.onLoop(numbers, environment, repo)
    } catch (err) {
      setFault(String(err instanceof Error ? err.message : err))
    } finally {
      setLooping(false)
    }
  }
  // Always through the list, even for one: a loop spends review rounds.
  const openLoop = () => setPicking(pickable.map((p) => p.number))
  const loopLabel = looping ? '루프를 여는 중…' : `리뷰 루프 (${pickable.length})`

  return (
    <aside data-ui-shell="rail" className="task-rail">
      <div className="rail-brand">
        <span className="brand-mark" aria-hidden />
        <strong className={WIDE}>wiki-agent</strong>
        {props.maintenance && <span className="maintenance-badge">유지보수</span>}
        {desktop && <div className="brand-tools">
          <NewWindowButton /><UpdateCard />
          <button onClick={props.onSettings} aria-label="설정" title="설정"><Gear size={17} /></button>
          {props.maintenance && props.themeControl}
        </div>}
      </div>

      {props.maintenance ? <div className="maintenance-doors"><Entrances onIntake={props.onIntake!} /></div> : <>
        <ModeSwitch mode="main" />
        <div className="rail-switch" role="group" aria-label="탐색">
          <button aria-pressed={!features} onClick={() => setFeatures(false)}>작업</button>
          <button aria-pressed={features} onClick={() => setFeatures(true)}>기능</button>
        </div>
        <div className="landscape-only hidden"><ProjectPicker {...props} /></div>
        {features && <nav className="destinations" aria-label="기능">
          {destination('projects', '프로젝트 · 연결' + (unwired ? ' · ' + unwired : ''), FolderGit2)}
          {focus('next', ListPlus)}
          {focus('ui', PanelsTopLeft)}
          {focus('refactor', Layers)}
          {destination('plan', '계획', CalendarDays)}
          <details><summary>더 보기</summary>
            {focus('wiki', BookOpen)}
            {destination('map', '지도', MapIcon)}
            {destination('architecture', '앱 구조', Network)}
            {destination('suite', '스위트', History)}
            {focus('retro', RotateCcw)}
          </details>
        </nav>}
        {!features && <div className="rail-primary">
          <h2 className={WIDE}>작업 목록</h2>
          <button type="button" onClick={props.onNew} aria-label="새 작업"
          title="다음 작업 대화에 한 줄 명세 틀을 넣는다. 명세의 [시작] 이 작업트리를 만든다">
            <Plus size={16} /> <span className={WIDE}>새 작업</span>
          </button>
        </div>}
      </>}
      <nav hidden={features} aria-label="작업" className="task-list">
        {props.maintenance && !tasks.length && <p className="rail-empty"><Inbox size={20} />아직 작업이 없다.</p>}
        {props.maintenance && [...RAIL_GROUPS, '명세 없음' as const].map((label) => {
          const list = tasks.filter((t) => (t.spec ? railGroup(t.spec) : '명세 없음') === label)
          return list.length > 0 && (
            <div key={label} className="mb-2">
              <Label>{label}</Label>
              {list.map((t) => <Row key={t.key} task={t} selected={t.key === selected} onSelect={props.onSelect}
                onMenu={onMenu(t)} />)}
            </div>
          )
        })}
        {!props.maintenance && [...names].filter(Boolean).map(name => {
          const local = name === repo
          const rows: RowTask[] = local ? tasks : props.others.filter(t => t.repo === name)
          const groups = new Map<string, RowTask[]>()
          for (const t of rows) {
            const group = t.phase === 'stop' ? '멈춤' : t.phase === 'ready' ? '머지 가능'
              : t.phase === 'queued' ? '머지 대기' : t.pr ? '리뷰 현황'
              : t.waiting ? '응답 대기' : t.busy || t.phase === 'work' ? '진행 중' : '시작 대기'
            groups.set(group, [...(groups.get(group) ?? []), t])
          }
          return <details className="repo-group" key={name + local} open={local || rows.some(t => t.key === selected)}>
            <summary title={name}>{name} · {rows.length}</summary>
            {!local && <button disabled={props.projectBusy} className="text-primary" onClick={() => props.onProject(name)}>프로젝트 열기</button>}
            {!rows.length && <p className="rail-empty">{local ? '아직 작업이 없다.' : '진행 중인 작업 없음'}</p>}
            {['리뷰 현황','응답 대기','머지 가능','머지 대기','진행 중','시작 대기','멈춤'].map(label => {
              const items = groups.get(label)
              return items && <details key={label} open className="status-group">
                <summary>{label} · {items.length}</summary>
                {items.map(t => <div key={t.key} className="task-entry">
                  <Row task={t} selected={t.key === selected} onSelect={props.onSelect} onMenu={local ? onMenu(t as Task) : undefined} />
                  {t.pr && <button title="리뷰 기록" aria-label={'리뷰 기록 #' + t.pr} onClick={() => props.onSelect(t.key, true)}><History size={16}/></button>}
                </div>)}
              </details>
            })}
          </details>
        })}
      </nav>

      {props.maintenance && <MainStatus />}
      <ProviderUsage />
      {!props.maintenance && !features && <>
        <div className="rail-actions rail-expanded">
          <button type="button" aria-label={loopLabel} disabled={pickable.length === 0 || looping} onClick={openLoop}
            className="rounded-md border border-sidebar-border px-2 disabled:text-muted-foreground"
            title="명세 없는 PR 과 멈춘 루프를 리뷰 루프에 넣는다">
            {loopLabel}
          </button>

          {fault && <p role="alert" className="text-sm text-destructive">{fault}</p>}
        </div>
      </>}
      {menu && (
        <div role="menu" style={{ left: menu.x, top: menu.y }}
          className="fixed z-50 min-w-28 rounded-md border border-border bg-popover p-1 text-popover-foreground shadow-md">
          <button type="button" role="menuitem" autoFocus onClick={() => setDoomed(menu)}
            className="w-full rounded px-2 py-1 text-left text-[12.5px] text-destructive hover:bg-secondary">
            삭제
          </button>
        </div>
      )}

      {doomed && (
        <Modal title="작업 삭제" onClose={() => setDoomed(null)} foot={(
          <>
            <Btn onClick={() => setDoomed(null)}>닫기</Btn>
            <Btn tone="danger" onClick={() => {
              const path = doomed.path
              setDoomed(null)
              props.onRemove(path)
            }}>
              삭제
            </Btn>
          </>
        )}>
          {doomed.shared ? <p><span className="font-mono text-[12.5px]">{doomed.name}</span> 작업을 목록에서 지우고 실행을 멈춘다.
            명세는 보관하며 저장소, 브랜치, 코드 변경과 PR은 남긴다.</p> : <p>
            <span className="font-mono text-[12.5px]">{doomed.name}</span> 작업트리를 지운다. 도는 에이전트와 리뷰 루프는
            멈추고, 커밋하지 않은 변경은 사라진다. 머지 전 작업이면 목록에서도 빠진다. 브랜치와 올린 PR 은 남긴다.
          </p>}
        </Modal>
      )}

      {picking && (
        <Modal title="리뷰 루프에 넣을 PR" onClose={() => setPicking(null)} foot={(
          <>
            <Btn onClick={() => setPicking(null)}>닫기</Btn>
            <Btn tone="primary" disabled={picking.length === 0} onClick={() => {
              const chosen = picking
              setPicking(null)
              void loop(chosen)
            }}>
              시작 ({picking.length})
            </Btn>
          </>
        )}>
          <label className="mb-3 flex flex-wrap items-center gap-2 text-[12.5px]">
            구현 환경
            <select aria-label="구현 환경" value={environment}
              onChange={(e) => setEnvironment(e.target.value as 'local' | 'claude-cloud' | 'external')}
              className="h-7 min-w-0 rounded-md border border-border bg-background px-2">
              <option value="local">로컬 구현 · 기존 리뷰</option>
              <option value="claude-cloud">Claude Code Cloud · 로컬 검증 후 리뷰</option>
              <option value="external">다른 환경 · 리뷰만, 수정은 외부에서</option>
            </select>
          </label>
          <ul className="space-y-2">
            {prs.map((p) => (
              <li key={p.number}>
                <label className={cn('flex items-start gap-2', !p.pickable && 'opacity-50')}>
                  <input type="checkbox" className="mt-0.5 accent-primary" disabled={!p.pickable}
                    checked={picking.includes(p.number)}
                    onChange={(e) => setPicking((now) => (e.target.checked
                      ? [...(now ?? []), p.number] : (now ?? []).filter((n) => n !== p.number)))} />
                  <span className="min-w-0">
                    <span className="font-mono text-[12px] text-muted-foreground">#{p.number}</span> {p.title}
                    {p.why && <span className="block text-[12.5px] text-faint">{p.why}</span>}
                  </span>
                </label>
              </li>
            ))}
          </ul>
        </Modal>
      )}
    </aside>
  )
}

function Label({ children }: { children: string }) {
  return <div className={cn('px-2 pt-1 pb-1 font-heading text-[11px] font-semibold text-faint', WIDE)}>{children}</div>
}

type RowTask = Pick<Task, 'key' | 'name' | 'pr' | 'round' | 'phase' | 'waiting' | 'busy' | 'line'> & Partial<Pick<Task, 'gate'>>

/** Minutes, rounded up past the first: "1분 안", "4분". */
const minutes = (s: number) => (s < 60 ? '1분 안' : `${Math.ceil(s / 60)}분`)

/** "최종 게이트 3분 12초 · 약 4분 남음 (3–6분)" while the task's gate runs, ticking each second. */
function useGateLabel(gate: Task['gate'] | undefined): string {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!gate) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [gate])
  if (!gate) return ''
  const s = Math.max(0, Math.floor(now / 1000 - gate.since))
  const label = `${gate.kind === 'final' ? '최종 게이트' : '게이트'} ${s >= 60 ? `${Math.floor(s / 60)}분 ${s % 60}초` : `${s}초`}`
  const eta = gate.eta
  if (!eta) return label
  if ('over' in eta) return `${label} · 평소보다 오래 걸림`
  const [mid, low, high] = [eta.total, eta.low, eta.high].map((t) => Math.max(0, t - s))
  return `${label} · 약 ${minutes(mid)} 남음${high - low >= 60 ? ` (${Math.floor(low / 60)}–${Math.ceil(high / 60)}분)` : ''}`
}

/** The task pane's header: the running gate with its time left, in the state word's place. */
export function GateOr({ gate, className, children }: { gate: Task['gate'] | undefined; className: string; children: ReactNode }) {
  const label = useGateLabel(gate)
  return label ? <span role="status" className="text-primary">{label}</span> : <span className={className}>{children}</span>
}

/** One task: its name, PR and round; then one word of state and what a
 *  person has to do.  */
function Row({ task: t, selected, onSelect, onMenu, title }: {
  task: RowTask; selected: boolean; onSelect: (key: string) => void; onMenu?: (e: MouseEvent) => void; title?: string
}) {
  const gate = useGateLabel(t.gate)
  const line = [gate, t.line].filter(Boolean).join(' · ')
  const tip = `${t.name}${t.pr ? ` #${t.pr}` : ''}${t.round ? ` R${t.round}` : ''} — ${line}`
  return (
    <button type="button" onClick={() => onSelect(t.key)} onContextMenu={onMenu} aria-current={selected}
      aria-label={'repo' in t ? t.repo + '/' + tip : undefined}
      title={title ?? tip}
      className="task-row">
      <span className="flex items-center gap-2">
        <span aria-hidden className={cn('size-2 shrink-0 rounded-full', t.waiting ? 'bg-wait' : DOT[t.phase],
          t.busy && 'animate-pulse')} />
        <span className={cn('task-name min-w-0 break-all text-[14px] font-semibold', WIDE)}>{t.name}</span>
        {(t.pr || t.round > 0) && (
          <span className={cn('ml-auto shrink-0 font-mono text-[12px] text-muted-foreground', WIDE)}>
            {t.pr ? `#${t.pr}` : ''}{t.round > 0 ? ` R${t.round}` : ''}
          </span>
        )}
      </span>
      {/* Wrapped, never cut: a gate's time left and a stop's reason are the point of the line. */}
      {gate && <span role="status" className={cn('task-state mt-0.5 block pl-4 font-mono text-[12px] text-primary', WIDE)}>{gate}</span>}
      {t.line && <span className={cn('task-state mt-0.5 block break-words pl-4 text-[12px]', t.waiting ? 'text-wait' : 'text-muted-foreground', WIDE)}>
        {t.line}
      </span>}

    </button>
  )
}

export function ProjectPicker({ options, repo, projectBusy, onProject }: Pick<Props, 'options' | 'repo' | 'projectBusy' | 'onProject'>) {
  const projects: Item[] = options?.projects.map((p) => ({ value: p.id, label: p.id,
    note: p.state })) ?? []
  return <Picker label="프로젝트" hideLabel width="w-full" items={projects} value={repo}
    disabled={projectBusy || !options} onPick={v => v && v !== repo && onProject(v)} />
}
