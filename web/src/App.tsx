import { UpdateCard } from '@/components/UpdateCard'
import { TokenUsage } from "@/components/ProviderUsage"
import { Sun, Moon, ClipboardList, Folder, History, List, ListOrdered, Map as MapIcon, Menu, MessagesSquare, Network, Plus, ShieldCheck } from 'lucide-react'
import { PlanStart } from '@/components/Plan'
import { desktopHost } from '@/lib/host'
import { remote, useMobileLayout } from '@/lib/mobile'
import { useCallback, useEffect, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { Agent } from '@/components/Agent'
import type { Choice } from '@/components/Toolbar'
import { Btn } from '@/components/Modal'
import { Peek } from '@/components/Peek'
import { Query, type Seed } from '@/components/Query'
import { Projects } from '@/components/Projects'
import { RepoMap } from '@/components/RepoMap'
import { Review, SetupCard } from '@/components/Review'
import { openPreferences } from '@/lib/desktop'
import { LiveChanges } from '@/components/LiveChanges'
import { Architecture } from '@/components/Architecture'
import { Suite } from '@/components/Suite'
import { GateOr, NewWindowButton, ProjectPicker, TaskRail } from '@/components/TaskRail'
import { FEATURE, NoTask, ProblemIntake, TaskStages } from '@/components/Maintenance'
import { useMaintenance } from '@/components/VerifyMain'
import type { View } from '@/components/TaskRail'
import { Terminal, closed } from '@/components/Terminal'
import * as api from '@/lib/api'
import type { Channel, LoopRow, LoopSettings, Options, Peek as PeekData, Pr, RunSummary, Spec, Switch, Worktree } from '@/lib/api'
import { LOOPING, elsewhere, shownState, tasks as taskList } from '@/lib/tasks'
import { leave } from '@/lib/leave'
import { cn } from '@/lib/utils'
import { useWork } from '@/lib/work'
import { notify, requestNotifications } from '@/lib/notifications'

type Tab = 'agent' | 'review' | 'terminal'
// What `[+ 새 작업]` puts in the next-task box: a spec in one go, the worktree
// made by its [시작]. The person writes the task after it.
const NEW_TASK = '이것 하나를 바로 명세로 만들어라. 되묻지 말고 완료 조건은 네가 정해라. 할 일을 줄이지 말고 전부 담아라.\n할 일: '

const TABS: { id: Tab; label: string }[] = [{ id: 'agent', label: '에이전트' }, { id: 'review', label: '리뷰' },
  ...(desktopHost ? [{ id: 'terminal' as const, label: '터미널' }] : [])]

// The state word's colour on the right pane's header: the rail's dot, in text.
const TONE: Record<string, string> = {
  draft: 'text-st-draft', work: 'text-st-work', review: 'text-st-review', ready: 'text-st-ready',
  queued: 'text-st-queued', stop: 'text-st-stop', done: 'text-faint', none: 'text-faint',
}

const NO_CHOICE: Choice = { model: '', effort: '' }
const valid = (cell?: Choice | null) => cell?.model?.trim() ? cell : undefined
const choiceOf = (s: api.TaskIdentity) => `spec:${s.repo}/${s.id}/${s.born}`

/** One window in three columns: the project's tasks on the left, the wiki —
 *  its conversation, its map, or every project — in the middle, and the
 *  selected task's agent, review and shell on the right. */
export default function App({ windowActive, theme, onTheme }: { windowActive: boolean; theme: 'dark' | 'light'; onTheme: () => void }) {
  const [channels, setChannels] = useState<Channel[]>([])
  const [options, setOptions] = useState<Options | null>(null)
  const [fault, setFault] = useState('')
  useEffect(() => {
    const request = () => { void requestNotifications().catch((err) => setFault(`알림 연결 실패 · ${err}`)) }
    const failed = (event: Event) => setFault(`알림 전송 실패 · ${(event as CustomEvent<string>).detail}`)
    window.addEventListener('pointerdown', request, { once: true })
    window.addEventListener('notification-failed', failed)
    return () => {
      window.removeEventListener('pointerdown', request)
      window.removeEventListener('notification-failed', failed)
    }
  }, [])
  const [sw, setSw] = useState<Switch | null>(null)
  const [rows, setRows] = useState<Worktree[]>([])
  const [{ specs, worker: savedWorker }, setSpecs] = useState<{ specs: Spec[]; worker?: Choice }>({ specs: [] })
  // A task's key: its worktree's path, or `spec:<id>` before it has one.
  const [selected, setSelected] = useState('')
  const [view, setView] = useState<View>('chat')
  // The map is drawn once it is first opened, and kept after.
  const [mapped, setMapped] = useState(false)
  const [seed, setSeed] = useState<Seed | null>(null)
  // The maintenance window (docs/plans/maintenance, step 4): the task is the page, the rest a drawer.
  const maintenance = useMaintenance() === true
  const [drawer, setDrawer] = useState(false)
  const [intake, setIntake] = useState(false)
  const intakeSeed = (text: string, kind: api.Intake) => {
    setSeed({ focus: 'next', text, kind })
    setView('chat')
    setDrawer(true)
    setMobilePane('chat')
    setLandscapeView('workspace')
    setIntake(false)
  }
  // A run's paths on the map, kept with the project it ran in: another
  // project's map never draws them.
  const [mapRun, setMapRun] = useState<{ repo: string; run: RunSummary } | null>(null)
  const [queryBusy, setQueryBusy] = useState(false)
  // Each task keeps its own work model (`choiceKey`): a model picked in one
  // task, or in another repository, never becomes another task's selection.
  const [choices, setChoices] = useState<Record<string, Choice>>({})
  const [peek, setPeek] = useState<{ data: PeekData | null; error?: string } | null>(null)
  const peekRequest = useRef(0)
  const closePeek = useCallback(() => {
    peekRequest.current++
    setPeek(null)
  }, [setPeek])
  // Dark unless the person chose light. Remembered per machine, not per server.
  // The list carries the project it was read for, and is shown only under
  // that project: right after a switch the old one still stands here.
  const [prs, setPrs] = useState<{ project: string; rows: Pr[] }>({ project: '', rows: [] })
  const [loopRows, setLoopRows] = useState<LoopRow[]>([])
  const [turnsElsewhere, setTurnsElsewhere] = useState<api.TurnRow[]>([])
  const [loopSettings, setLoopSettings] = useState<LoopSettings | null>(null)
  const [modelSaves, setModelSaves] = useState<Record<string, { card: string; error: string } | null | undefined>>({})
  const settingsRead = useRef(0)
  const saving = useRef(new Set<string>())
  const readSettings = useCallback(() => {
    const request = ++settingsRead.current
    void api.getLoopSettings().then(value => {
      if (request === settingsRead.current) setLoopSettings(value)
    }).catch(() => {})
  }, [])
  async function saveModels(settings: LoopSettings, card: string) {
    const repo = settings.repo!
    if (saving.current.has(repo)) return
    saving.current.add(repo)
    setModelSaves(prev => ({ ...prev, [repo]: null }))
    const request = ++settingsRead.current
    try {
      const saved = await api.setLoopSettings(settings)
      if (request === settingsRead.current && saving.current.size === 1) setLoopSettings(saved)
      else readSettings()
      setModelSaves(prev => ({ ...prev, [repo]: undefined }))
    } catch (e) {
      const error = e instanceof Error ? e.message : String(e)
      setModelSaves(prev => ({ ...prev, [repo]: { card, error } }))
    } finally { saving.current.delete(repo) }
  }
  useEffect(() => {
    const sync = (event?: StorageEvent) => {
      if (!event || event.key === 'settings-changed') {
        void api.getSwitch().then(setSw).catch(() => {})
        readSettings()
      }
    }
    const local = () => sync()
    window.addEventListener('storage', sync)
    window.addEventListener('preferences-saved', local)
    return () => { window.removeEventListener('storage', sync); window.removeEventListener('preferences-saved', local) }
  }, [readSettings])
  const [tab, setTab] = useState<Tab>('agent')
  const [chosenPane, setMobilePane] = useState<'tasks' | 'chat' | 'task'>()
  const mobilePane = chosenPane ?? (maintenance ? 'tasks' : 'chat')
  const [desktopView, setDesktopView] = useState<'workspace' | 'chat' | 'task' | null>(null)
  const [landscapeView, setLandscapeView] = useState<'workspace' | 'chat' | 'task'>('workspace')
  const [landscapeRail, setLandscapeRail] = useState(true)
  const [focus, setFocus] = useState('wiki')
  const [reading] = useState(() => new Map<string, number>())
  const [external, setExternal] = useState<Spec>()
  const work = useWork()
  const repo = channels[0]?.repo ?? ''

  // Only the newest listing lands. One for the previous project could come
  // back after the new project's and fill its rail with the old worktrees.
  const listing = useRef(0)
  // The project the screen shows, set only by `follow` (and the first load).
  // Every list from the server is judged against it by what it says, not by
  // when it was asked: a channel list for another project is dropped, and so
  // is a worktree list, which instead makes the screen follow. Late answers
  // come from several places — the first load, a switch, the query pane after
  // each answer — and one of them once turned the screen back a project.
  const expected = useRef('')

  const accept = useCallback((list: Channel[]) => {
    const of = list[0]?.repo ?? ''
    if (expected.current && of !== expected.current) return
    expected.current = of
    api.claim(of)
    setChannels(list)
    if (!list.length) { setView('projects'); setMobilePane('chat') }
  }, [])

  /** The screen moves to project `now`, however it learned of it — its own
   *  switch, or the hub after its repository left the disk. The
   *  old project's worktrees and selection go at that moment, not when the
   *  new list arrives: until then, or if it never does, they stood under the
   *  new name and could be picked. The channels are read again after. */
  const follow = useCallback((now: string) => {
    expected.current = now
    api.claim(now)
    listing.current++
    closePeek()
    setRows([])
    setSpecs({ specs: [] })
    setSelected('')
    setChannels((list) => list.map((c) => ({ ...c, repo: now })))
    return api.getChannels().then(accept)
  }, [accept, closePeek])

  // The server refused this screen's project because its repository left the
  // disk. Whatever asked, the screen follows to the hub it named.
  useEffect(() => {
    const onMoved = (e: Event) => {
      const to = (e as CustomEvent<string>).detail
      if (to && to !== expected.current) follow(to).catch(() => {})
    }
    window.addEventListener('project-moved', onMoved)
    return () => window.removeEventListener('project-moved', onMoved)
  }, [follow])

  // Worktrees of other projects the rail lists — a loop, a running turn. One
  // of them stays selected when this project's list does not have it.
  const away = useRef(new Set<string>())
  // The spec of the task on screen, for a listing that drops its worktree.
  const picked = useRef<string | null>(null)

  const refresh = useCallback(() => {
    const mine = ++listing.current
    return api.getWorktrees()
      .then(({ project, rows }) => {
        if (mine !== listing.current) return
        if (project !== expected.current) {
          follow(project).catch(() => {})
          return
        }
        setRows(rows)
        setSelected((key) => {
          if (key.startsWith('spec:') || rows.some((r) => r.path === key) || away.current.has(key)) return key
          // A worktree removed under its task leaves that task keyed by its spec. Another
          // spec naming the same checkout is never taken for it.
          return picked.current ? `spec:${picked.current}` : ''
        })
      })
      .catch((err) => mine === listing.current && setFault(String(err)))
  }, [follow])

  // A turn may publish a PR or change the saved worker. Refresh both together.
  const specsRead = useRef(0)
  const readSpecs = useCallback(() => {
    const request = ++specsRead.current
    return api.getSpecs().then(({ project, specs, worker }) => {
      if (request === specsRead.current && project === expected.current) setSpecs({ specs, worker: valid(worker) })
    }).catch(() => {})
  }, [])

  // The pull requests the loop button counts, and every project's loops for
  // the rail's other-projects group.
  const readPrs = useCallback(() => {
    return api.getPrs()
      .then(({ project, rows }) => project === expected.current && setPrs({ project, rows }))
      .catch(() => {})
  }, [])
  // By request order: a slow read from before a turn ended never puts that turn back.
  const loopsAsked = useRef(0)
  const loopsShown = useRef(0)
  const readLoops = useCallback(() => {
    const mine = ++loopsAsked.current
    return api.getLoops()
      .then(({ loops, turns }) => {
        if (mine < loopsShown.current) return
        loopsShown.current = mine
        setLoopRows(loops)
        setTurnsElsewhere(turns)
      })
      .catch(() => {})
  }, [])

  useEffect(() => {
    // The list first: it names the project, and every other request waits
    // for that (`api.claim`).
    api.getChannels()
      .then((list) => {
        accept(list)
        return api.getSwitch()
      })
      .then(setSw)
      .catch(() => setFault('서버가 안 뜬 것 같다 — tool\\app.cmd, 또는 python tool/main'))
    // Apart, because listing Codex's models starts Codex. The screen does not
    // wait on that; only the pickers do.
    // The server never waits on Codex for them: a first model list still coming is read again (`watchOptions`).
    let watching = new AbortController()
    api.watchOptions(setOptions, watching.signal).catch((err) => setFault(String(err)))
    // The projects' connection states ride on the options; the rail shows
    // the current one's, so a connection read again reads them again.
    const reread = () => {
      watching.abort()
      watching = new AbortController()
      void api.watchOptions(setOptions, watching.signal).catch(() => {})
      if (!expected.current) void api.getChannels().then(accept).catch(() => {})
    }
    window.addEventListener('connect-changed', reread)
    return () => {
      watching.abort()
      window.removeEventListener('connect-changed', reread)
    }
  }, [])

  // The project decides which worktrees exist. Whatever else changes them —
  // an agent writing, a merge elsewhere — is picked up when the window comes
  // back into focus.
  useEffect(() => {
    if (!repo) return
    const both = () => {
      // The maintenance server has its own feed, but shares the translation setting.
      api.getSwitch().then(setSw).catch(() => {})
      refresh()
      readSpecs()
      readPrs()
      readLoops()
    }
    both()
    readSettings()
    window.addEventListener('focus', both)
    return () => window.removeEventListener('focus', both)
  }, [repo, refresh, readSpecs, readPrs, readLoops, readSettings])

  // What the server changes by itself — a loop moving a spec, a turn it
  // started — arrives on one stream. The lists are read again shortly after
  // (a burst of changes is one read), a window showing the worktree of a
  // server-started turn attaches to it, and a loop that comes to wait on an
  // approval, or a merge into an unreviewed base, notifies once.
  const feedCursor = useRef<number | undefined>(undefined)
  const feedGeneration = useRef<string | undefined>(undefined)
  const notified = useRef(new Set<string>())
  const [feedEpoch, setFeedEpoch] = useState(0)
  useEffect(() => {
    const reconnect = () => setFeedEpoch((n) => n + 1)
    const visible = () => { if (!document.hidden) reconnect() }
    window.addEventListener('mobile-reconnect', reconnect)
    document.addEventListener('visibilitychange', visible)
    return () => {
      window.removeEventListener('mobile-reconnect', reconnect)
      document.removeEventListener('visibilitychange', visible)
    }
  }, [])
  useEffect(() => {
    if (!repo) return
    const stop = new AbortController()
    const seen = new Map<string, LoopRow>()
    let timer: number | undefined
    // One burst of reads at a time (bursts 800 ms apart piled up on a busy server and a switch waited
    // behind them); changes during one are read once after it, spending any debounce still pending.
    let reading = false, again = false
    const burst = () => {
      reading = true
      void Promise.allSettled([refresh(), readSpecs(), readLoops(), readPrs()]).finally(() => {
        reading = false
        if (again && !stop.signal.aborted) { again = false; window.clearTimeout(timer); burst() }
      })
    }
    const soon = () => {
      window.clearTimeout(timer)
      timer = window.setTimeout(() => (reading ? (again = true) : burst()), 800)
    }
    const resync = () => {
      soon()
      api.getChannels().then(accept).catch(() => {})
      api.getSwitch().then(setSw).catch(() => {})
      window.dispatchEvent(new Event('server-resync'))
    }
    const on = (ev: api.FeedEv) => {
      feedCursor.current = ev.seq
      if (ev.kind === 'notice') {
        const key = `${ev.ts}:${ev.seq}`
        if (!notified.current.has(key) && Date.now() / 1000 - ev.ts < 120) {
          notified.current.add(key)
          void notify(ev.title, ev.body)
        }
        return
      }
      if (ev.kind === 'conversation') {
        window.dispatchEvent(new CustomEvent('conversation-changed', { detail: ev.cid }))
        api.getChannels().then(accept).catch(() => {})
        return
      }
      // Every record of a worktree reads it again (`useWork`): this window's, and the oneshot window's own.
      if (ev.kind === 'work-record' || ev.kind === 'turn') {
        window.dispatchEvent(new CustomEvent('work-turn', { detail: { path: ev.path, turn: ev.kind === 'turn' ? ev.turn : undefined } }))
        soon()   // a turn's start too: the running turns (`/api/loops`) decide a stopped task's state
        return
      }
      if (ev.kind === 'work-state') {
        window.dispatchEvent(new CustomEvent('work-state', { detail: ev.path }))
        return
      }
      if (ev.kind === 'sync') {
        resync()
        return
      }
      if (ev.kind === 'connect') {
        window.dispatchEvent(new Event('connect-changed'))
        return
      }
      if (ev.kind === 'review') {
        window.dispatchEvent(new CustomEvent('review-turn', { detail: ev }))
        return
      }
      window.dispatchEvent(new Event('spec-changed'))
      const key = `${ev.repo}/${ev.id}`
      const before = seen.get(key)
      seen.set(key, ev)
      const name = `${ev.repo} · ${ev.id}${ev.pr ? ` #${ev.pr}` : ''}`
      if (ev.waiting && !before?.waiting && LOOPING.test(ev.state)) notify('리뷰 루프가 승인을 기다린다', name)
      if (ev.state !== before?.state && ev.state === '머지 가능') void notify('리뷰 완료 · 머지 가능', name)
      if (ev.state !== before?.state && ev.state === '멈춤') void notify('작업이 멈췄다', `${name} · ${ev.stopped?.reason ?? ''}`)
      if (ev.stopped?.reason === '검토하지 않은 base 에 머지됨' && before?.state !== '멈춤') {
        notify('검토하지 않은 base 에 머지됐다', name)
      }
      soon()
    }
    void (async () => {
      while (!stop.signal.aborted) {
        try {
          await api.loopEvents(on, stop.signal, feedCursor.current, (cursor, generation) => {
            if (stop.signal.aborted) return
            if (cursor !== undefined) feedCursor.current = cursor
            if (generation !== undefined) feedGeneration.current = generation
            resync()
            window.dispatchEvent(new Event('mobile-connected'))
          }, feedGeneration.current)
        } catch {
          // Dropped or aborted; tried again below unless aborted.
        }
        if (!stop.signal.aborted) {
          window.dispatchEvent(new Event('mobile-disconnected'))
          await new Promise((r) => window.setTimeout(r, 2000))
        }
      }
    })()
    return () => {
      stop.abort()
      window.clearTimeout(timer)
    }
  }, [repo, feedEpoch, refresh, readSpecs, readLoops, readPrs, accept])

  // Open approvals by worktree, as this window's streams know them.
  // With `turn`, that turn's alone: a shared checkout's streamed turn may not be the listed owner's yet.
  const asks = (p: string, turn?: string) => (work.turns[p] ?? []).filter((t) => t.pending && (!turn || t.turn === turn))
    .flatMap((t) => t.steps).filter((s) => s.kind === 'approval' && s.answer === undefined).length
  // Another project's rows are keyed by task (`loop:` / `turn:`): several share one checkout path.
  const others = elsewhere(loopRows, turnsElsewhere, repo, asks, (p) => {
    const last = work.turns[p]?.findLast((t) => t.pending)
    return last?.turn || work.live[p] || undefined   // the log's turn once the stream dropped
  })
  const other = others.find((o) => o.key === selected)
  const path = other ? other.path : /^(spec|loop|turn):/.test(selected) ? '' : selected
  // The checkout's running turn is another task's: the pane shows it and steers nothing. By any source: the
  // stream knows a turn first; the work log and the listing still name it when the stream has dropped.
  const lastTurn = path ? work.turns[path]?.findLast((t) => t.pending) : undefined   // the running one, wherever it stands
  const notMine = (turn?: string) => !turn || !other || turn !== other.turn
  const foreign = !!other && ((!!lastTurn?.pending && notMine(lastTurn.turn)) || (!!work.live[path] && notMine(work.live[path]))
    || turnsElsewhere.some((t) => t.path === other.path && notMine(t.turn)))
  useEffect(() => {
    if (path) work.load(path)
  }, [path, work])
  // Held by the log's turn alone (the stream is gone): read it again on each pick and each listing, so a
  // read that failed as the turn ended never keeps the checkout locked.
  const heldByLog = !!other && !lastTurn?.pending && !!work.live[path]
  const recheck = work.recheck
  useEffect(() => {
    if (heldByLog) recheck(path)
  }, [heldByLog, selected, loopRows, path, recheck])

  const running = Object.values(work.turns).filter((turns) => turns.some((t) => t.pending)).length
  const runningNow = useRef(running)
  useEffect(() => {
    if (running < runningNow.current) readSpecs()
    runningNow.current = running
  }, [running, readSpecs])
  // Closing the last app window takes the server down, and every window's work
  // with it (`leave`). A browser tab is not asked: closing it leaves the server.
  useEffect(() => {
    if (!desktopHost) return
    let off: (() => void) | undefined
    let gone = false
    import('@tauri-apps/api/window').then(({ getCurrentWindow }) =>
      getCurrentWindow().onCloseRequested(async (event) => {
        if (!await leave(true)) event.preventDefault()
      }),
    ).then((unlisten) => {
      if (gone) unlisten()
      else off = unlisten
    })
    return () => {
      gone = true
      off?.()
    }
  }, [])

  const project = useCallback(async (next: string) => {
    const wiki = channels.find((c) => c.id === 'wiki') ?? channels[0]
    if (!wiki) return
    setFault('')
    try {
      const { repo: now } = await api.setConfig(wiki.id, { repo: next })   // a switch sets no model
      // The server has switched; the screen follows from this answer, not
      // from the next request — if that one failed, the picker stayed on the
      // old project while every API answered for the new one.
      await follow(now)
    } catch (err) {
      setFault(String(err))
    }
  }, [channels, follow])

  // The server's `busy` is as old as the last listing; a turn this window is
  // streaming is known here first.
  const busy = (p: string) => Boolean(rows.find((r) => r.path === p)?.busy || work.turns[p]?.some((t) => t.pending))
  // A turn the server lists for this spec (`/api/loops`, every project's): a path alone, or a turn of no known
  // owner, is a shared checkout's other task as often as this one's.
  const turning = (p: string, s: { repo: string; id: string }) =>
    turnsElsewhere.some((t) => t.path === p && t.spec?.repo === s.repo && t.spec?.id === s.id)
  const list = taskList(specs, rows, asks, busy, turning)
  const task = list.find((t) => t.key === selected)
  const taskTitle = task?.name ?? (other ? `${other.repo}/${other.name}` : '작업 선택')
  // A task picked by its spec before the worktree list arrived is keyed by
  // the worktree once it does; the selection follows instead of going blank.
  const moved = !task && selected.startsWith('spec:')
    ? list.find((t) => t.spec && `spec:${t.spec.id}` === selected)?.key : undefined
  if (moved) setSelected(moved)
  const pickedId = task?.spec?.id ?? null
  useEffect(() => { picked.current = pickedId }, [pickedId])
  // A PR adopted again can reuse the same repository and id with a new birth time.
  const owning = task?.spec ?? other?.spec
  // A task's own, in either project's rail: its spec, or else its checkout (a standalone turn).
  const sender = owning ? `${owning.repo}/${owning.id}` : `path:${path}`
  // Every pane without a checkout shares the worker selected for new starts.
  const blank = `new:${repo}`
  const startChoice = valid(choices[blank]) ?? savedWorker ?? NO_CHOICE
  const empty = !other && !task?.row
  const choiceKey = empty ? blank : owning ? choiceOf(owning) : selected
  const conversation = owning ? choiceOf(owning) : choiceKey
  const pinned = task?.spec?.refactor?.roles || task?.spec?.oneshot?.models ? valid(task.spec.cell) : undefined
  const choice = (other?.busy ? valid(other.cell) : undefined) ?? pinned ?? valid(choices[choiceKey]) ?? (empty ? startChoice : valid(task?.spec?.cell) ?? valid(other?.cell)) ?? savedWorker ?? NO_CHOICE
  const setChoice = (c: Choice) => setChoices((all) => ({ ...all, [choiceKey]: c }))

  const order = useCallback(async (text: string) => {
    if (!choice.model) return setFault('작업 모델을 먼저 선택하세요')
    await work.send(path, text, choice)
    readSpecs()
    refresh()
    api.getSwitch().then(setSw).catch(() => {})
  }, [path, choice, work, refresh, readSpecs])

  // A started or reopened task branch: reload its own conversation even though the path did not change.
  const opened = useCallback((path: string) => {
    work.forget(path)
    work.load(path, true)
    readSpecs()
    refresh()
    setSelected(path)
    setTab('agent')
    setMobilePane('task')
    setDesktopView(null)
    setLandscapeView('workspace')
  }, [readSpecs, refresh, work])

  // `[시작]`: create or reopen a task branch in the same repository directory.
  const start = useCallback(async (id: string, picked = startChoice) => {
    const target = specs.find((spec) => spec.id === id)
    // Reopening runs no turn, so it takes no model: the task keeps its own.
    if (target && target.state !== '정리됨') return opened((await api.checkoutSpec(id)).path)
    if (!picked.model) throw new Error('작업 모델을 먼저 선택하세요')
    const { path } = await api.startSpec(id, picked)
    if (target) setChoices((all) => ({ ...all, [choiceOf(target)]: picked }))
    opened(path)
  }, [startChoice, opened, specs])

  // `[계획]`: the server made the plan's branch and runs its planner there;
  // selecting it attaches to the planner's turn like any other.
  const planned = useCallback((spec: api.Spec) => {
    readSpecs()
    refresh()
    if (spec.worktree) {
      work.forget(spec.worktree)
      work.load(spec.worktree, true)
      setSelected(spec.worktree)
    }
    setTab('agent')
    setMobilePane('task')
    setDesktopView(null)
    setLandscapeView('workspace')
  }, [readSpecs, refresh, work])

  const showPeek = useCallback(async (file: string, line: number, review?: api.ReviewSource) => {
    if (!review && !path) return
    const ticket = ++peekRequest.current
    setMobilePane('task')
    setPeek({ data: null })
    try {
      const data = review ? await api.reviewPeek(review, file, line) : await api.peek(path, file, line)
      if (ticket === peekRequest.current) setPeek({ data })
    } catch (err) {
      if (ticket === peekRequest.current) setPeek({ data: null, error: String(err) })
    }
  }, [path])

  const remove = useCallback(async (target: string, force = false) => {
    setFault('')
    try {
      if (target.startsWith('spec:')) {
        const id = target.slice(5)
        const removed = specs.find((s) => s.id === id)
        const active = removed?.worktree && rows.some((r) => r.path === removed.worktree
          && (removed.workspace_mode !== 'branch' || r.branch === (removed.branch ?? removed.id)))
        if (selected === target || (active && removed?.worktree === selected)) {
          flushSync(() => setSelected(''))
        }
        if (active && removed?.worktree) await closed(removed.worktree)
        await api.deleteTask(id)
        if (active && removed?.worktree) {
          work.forget(removed.worktree)
          work.dismiss(removed.worktree)
        }
        refresh()
        readSpecs()
        return
      }
      // A terminal's shell may stand in that folder, and Windows will not
      // delete a directory a process stands in. Rendered now so a selected
      // one starts closing; then every close there is waited on — one
      // started a moment ago by selecting elsewhere counts too.
      if (target === selected) flushSync(() => setSelected(''))
      await closed(target)
      await api.removeWorktree(target, force)
      // The same task name makes the same path again; its turns must not
      // come back with it.
      work.forget(target)
      work.dismiss(target)
      refresh()
      readSpecs()
    } catch (err) {
      setFault(String(err instanceof Error ? err.message : err))
    }
  }, [selected, specs, rows, work, refresh, readSpecs])

  // The rail leaves a terminal's changes to the next read: when the person
  // leaves the terminal tab, the worktree list is read again.
  const pick = useCallback((next: Tab) => {
    if (tab === 'terminal' && next !== 'terminal') refresh()
    setTab(next)
  }, [tab, refresh])

  const otherKeys = new Set(others.map((o) => o.key))
  useEffect(() => {
    away.current = new Set(otherKeys)
  })
  // A worktree of another project has no row in this project's list; the
  // pane still shows it, and a new instruction there is refused by the server.
  const row = task?.row ?? (other
    ? { path: other.path, name: other.name, branch: '', dirty: false, merged: false, live: true, busy: false }
    : undefined)
  const remoteKey = other?.spec && choiceOf(other.spec)
  const remoteRepo = other?.spec?.repo
  const [remoteRefresh, setRemoteRefresh] = useState(0)
  function reviewChanged() {
    readSpecs()
    readLoops()
    readPrs()
    // A new PR head need not change any of the fields in the other project's rail row.
    if (remoteKey) setRemoteRefresh(n => n + 1)
  }
  useEffect(() => {
    if (!remoteRepo) return
    let current = true
    api.getSpecs(remoteRepo).then(result => {
      if (current) setExternal(result.specs.find(s => choiceOf(s) === remoteKey))
    }).catch(e => { if (current) { setExternal(undefined); setFault(String(e)) } })
    return () => { current = false }
  }, [remoteKey, remoteRepo, other?.round, other?.pr, other?.line, remoteRefresh])
  const spec = task?.spec ?? (external && choiceOf(external) === remoteKey ? external : null)
  const setupKey = spec?.pr ? JSON.stringify([choiceOf(spec), spec.pr.number, spec.pr.head]) : ''
  const modelSave = spec && modelSaves[spec.repo]
  const eligibleTurn = lastTurn?.turn && !foreign && !turnsElsewhere.some(t => t.path === path &&
    (t.turn !== lastTurn.turn || (owning && (!t.spec || choiceOf(t.spec) !== choiceOf(owning)))))
  const waiting = (task?.waiting || other?.waiting) ?? false
  const mode = api.modeOf(sw)
  const on = mode !== 'off'
  const full = mode === 'full'
  const tidy = row && task?.row && row.merged && !row.dirty && !task.busy
  const reference = !maintenance && (focus === 'wiki' || focus === 'retro')
  const pane = reference || (!maintenance && view !== 'chat') ? 'chat' : desktopView ?? (selected && focus !== 'ui' ? 'workspace' : 'chat')
  const visiblePane = peek && pane === 'chat' ? 'workspace' : pane
  const layout = useMobileLayout()
  const showDestination = layout === 'portrait' ? mobilePane === 'chat'
    : layout === 'landscape' ? landscapeView !== 'task' && (!maintenance || drawer)
    : maintenance ? drawer : visiblePane !== 'task'
  const navigate = (v: View) => {
    closePeek()
    if (v === 'map') setMapped(true)
    setView(v)
    setMobilePane('chat')
    if (landscapeView === 'task') setLandscapeView('workspace')
  }
  const newTask = () => {
    setDesktopView(null)
    navigate('chat')
    setSeed({ focus: 'next', text: NEW_TASK })
  }
  const themeControl = <button aria-label={theme === 'dark' ? '밝은 테마' : '어두운 테마'} onClick={onTheme}>
    {theme === 'dark' ? <Sun size={18}/> : <Moon size={18}/>}</button>
  const projects = <ProjectPicker repo={repo} options={options} projectBusy={queryBusy} onProject={project} />
  return (
    <div data-ui-shell={maintenance ? 'maintenance' : 'workspace'} data-view={view} data-pane={visiblePane}
      data-mobile-pane={mobilePane} data-landscape-view={landscapeView} data-landscape-rail={landscapeRail}
      data-drawer={drawer} className="app-shell grid h-dvh overflow-hidden">
      {!maintenance && layout === 'desktop' && <header className="workspace-heading" data-ui-shell="topbar">
        <div className="project-switch">{themeControl}<Folder size={20} />{projects}</div>
        {view === 'map' && <Btn onClick={() => navigate('chat')}>작업 공간으로</Btn>}
        {view === 'chat' && !reference && <div role="tablist" aria-label="작업 공간">
          {([['chat', '대화', MessagesSquare], ['workspace', '함께', Network], ['task', '작업', ClipboardList]] as const).map(([id, label, Icon]) =>
            <button key={id} role="tab" aria-selected={pane === id}
              onClick={() => { setDesktopView(id); setView('chat') }}>
              <Icon size={17} />{label}</button>)}
        </div>}
      </header>}
      <header className="mobile-header hidden shrink-0 items-center gap-2 border-b border-border bg-card px-3">
        {!maintenance && <div className="project-switch"><Folder size={20} />{projects}</div>}
        <h1 className="min-w-0 flex-1 truncate text-[16px] font-semibold" title={mobilePane === 'task' ? taskTitle : repo}>
          <span className="portrait-title">{maintenance && <span className="maintenance-badge mr-2">유지보수</span>}{mobilePane === 'tasks' ? '작업 목록' : mobilePane === 'task' ? taskTitle : repo || 'wiki-agent'}</span>
          <span className="landscape-only hidden" title={`${repo} · ${taskTitle}`}>{repo || 'wiki-agent'} · {taskTitle}</span>
        </h1>
        <div className="landscape-only hidden shrink-0 items-center gap-2">
          <Btn tone="ghost" aria-label={landscapeRail ? '작업 목록 접기' : '작업 목록 펼치기'}
            aria-expanded={landscapeRail} onClick={() => setLandscapeRail((open) => !open)}>목록</Btn>
          <div role="group" aria-label="가로 작업 공간" className="flex rounded-md border border-border">
            {([{ id: 'workspace', label: '함께' }, { id: 'chat', label: '대화' }, { id: 'task', label: '작업' }] as const).map((pane) => (
              <Btn key={pane.id} tone={landscapeView === pane.id ? 'primary' : 'ghost'} aria-pressed={landscapeView === pane.id}
                className={landscapeView === pane.id ? 'landscape-selected' : 'text-muted-foreground'}
                onClick={() => { setLandscapeView(pane.id); setView('chat') }}>{pane.label}</Btn>
            ))}
          </div>
          <Btn tone="ghost" aria-pressed={view === 'map'} onClick={() => {
            if (view !== 'map') setMapped(true)
            setView(view === 'map' ? 'chat' : 'map')
            if (landscapeView === 'task') setLandscapeView('workspace')
          }}>{view === 'map' ? '대화로' : '지도'}</Btn>
          <Btn tone="ghost" aria-label="앱 구조" aria-pressed={view === 'architecture'} onClick={() => {
            setView(view === 'architecture' ? 'chat' : 'architecture')
            if (landscapeView === 'task') setLandscapeView('workspace')
          }}>구조</Btn>
          <Btn tone="ghost" aria-label="스위트" aria-pressed={view === 'suite'} onClick={() => {
            setView(view === 'suite' ? 'chat' : 'suite')
            if (landscapeView === 'task') setLandscapeView('workspace')
          }}><ListOrdered className="size-4" /></Btn>
        </div>
        {themeControl}{layout !== 'desktop' && !remote && <UpdateCard />}<NewWindowButton />
        {!maintenance && <button className="portrait-header-action" aria-label="새 작업" onClick={newTask}><Plus /></button>}
        {mobilePane === 'task' && tidy && <Btn tone="ghost" className="portrait-header-action" onClick={() => void remove(row!.path)}>정리</Btn>}
        <button type="button" aria-label="설정" onClick={() => void openPreferences('settings').catch((e) => setFault(String(e)))} className="grid size-11 shrink-0 place-items-center rounded-md text-muted-foreground">
          <Menu className="size-5" />
        </button>
      </header>
      <TaskRail
        themeControl={themeControl}
        channels={channels}
        focus={focus}
        onFocus={id => {
          navigate('chat')
          if (desktopView === 'task') setDesktopView('workspace')
          setFocus(id)
        }}
        repo={repo}
        options={options}
        // Running tasks keep their own repository. The server can still refuse a switch.
        projectBusy={queryBusy}
        view={showDestination ? view : null}
        tasks={list}
        others={others}
        loops={loopRows}
        selected={selected}
        prs={prs.project === repo ? prs.rows : []}
        onProject={project}
        onView={navigate}
        onSelect={(key, review) => {
          closePeek()
          pick(review ? 'review' : 'agent')
          setView('chat')
          if ((reference && layout === 'desktop') || key.startsWith('spec:')) setFocus('next')
          setSelected(key)
          setMobilePane('task')
          setDesktopView('workspace')
          setLandscapeView('workspace')
        }}
        onRemove={(target) => void remove(target, true)}
        maintenance={maintenance}
        onIntake={(kind) => kind === 'problem' ? setIntake(true) : intakeSeed(FEATURE, 'feature')}
        onSettings={() => void openPreferences('settings').catch((e) => setFault(String(e)))}
        onNew={newTask}
        onLoop={async (numbers, environment, owner) => {
          // Asked here, on a click: a browser grants it only to a gesture.
          void requestNotifications().catch((err) => setFault(`알림 연결 실패 · ${err}`))
          // The work model chosen here runs the loop's repairs of a spec that names none.
          const { results } = await api.startLoops(numbers, environment, owner, choice)
          readPrs()
          readSpecs()
          refresh()
          const failed = results.filter((r) => r.error)
          if (failed.length) throw new Error(failed.map((r) => `#${r.number} — ${r.error}`).join(' · '))
        }}
      />

      {fault && <div role="alert" className="workspace-fault">
        <span className="min-w-0 flex-1 whitespace-pre-wrap">{fault}</span>
        <button type="button" className="shrink-0 hover:underline" onClick={() => setFault('')}>닫기</button>
      </div>}
      <main aria-label={maintenance ? '참고' : undefined} hidden={layout === 'desktop' && (maintenance ? !drawer : visiblePane === 'task')} className={cn('conversation-pane flex min-h-0 min-w-0 flex-col',
        maintenance ? cn('order-3 border-l border-border', !drawer && 'hidden') : visiblePane === 'workspace' && 'border-r border-border')}>
        {maintenance && <header className="flex items-center gap-3 p-2">
          <h1>참고</h1>
          {(['chat', 'map', 'architecture', 'suite'] as const).map((v, i) =>
            <Btn key={v} aria-pressed={view === v} onClick={() => navigate(v)}>{['대화', '지도', '앱 구조', '스위트'][i]}</Btn>)}
        </header>}
        {/* The conversation and the map stay mounted: an answer streaming in
            one focus is not cut by a look at the map, nor the map redrawn. */}
        <div className={cn('min-h-0 flex-1', view !== 'chat' && 'hidden')}>
          <Query active={focus} setActive={setFocus} reading={reading}
            onPlan={() => navigate('plan')}
            channels={channels}
            options={options}
            on={on}
            seed={seed}
            onChannels={accept}
            onBusy={setQueryBusy}
            specs={specs}
            selectedSpec={task?.spec ?? null}
            onSpecs={readSpecs}
            onStart={start} startChoice={startChoice}
            worker={{ savedWorker, startChoice: choice }}
            onPlanned={planned}
            onMapRun={(run) => {
              setMapRun({ repo, run })
              setMapped(true)
              setView('map')
            }}
            maintenance={maintenance}
          />
        </div>
        <PlanStart repo={repo} open={view === 'plan'} active={windowActive && showDestination} options={options} onClose={() => navigate('chat')}
          onStarted={spec => { if (expected.current === repo) { navigate('chat'); setFocus('next'); planned(spec) } }} />
        {mapped && (
          <div className={cn('min-h-0 flex-1', view !== 'map' && 'hidden')}>
            <RepoMap repo={repo} active={windowActive && showDestination && view === 'map'} onDraft={id => {
                if (expected.current !== repo) return
                readSpecs()
                setSelected('spec:' + id)
                setFocus('next')
                navigate('chat')
                setDesktopView('workspace')
              }} on={full} run={mapRun?.repo === repo ? mapRun.run : null}
              onRunClose={() => setMapRun(null)} onAsk={(text) => {
              setSeed({ focus: 'wiki', text })
              setView('chat')
            }} />
          </div>
        )}
        {view === 'architecture' && repo && <div className="min-h-0 flex-1"><Architecture key={repo} repo={repo} theme={theme} korean={full} /></div>}
        {view === 'suite' && repo && <div className="min-h-0 flex-1"><Suite key={repo} repo={repo} korean={on} progressOn={full}
          onPeek={showPeek} onOpen={(cell) => {
            const target = list.find((t) => cell.task ? t.spec?.id === cell.task : t.path === cell.path)
            if (!target) { setFault('이 실행의 작업은 현재 목록에 없다. 스위트에서 기록을 확인해라.'); return }
            closePeek()
            setView('chat')
            if (reference && layout === 'desktop') setFocus('next')
            setSelected(target.key)
            setTab(cell.kind === 'review' ? 'review' : 'agent')
            setMobilePane('task')
            setDesktopView('workspace')
            setLandscapeView('workspace')
          }} /></div>}
        {view === 'projects' && <div className="min-h-0 flex-1"><Projects current={repo} options={options} /></div>}
      </main>

      <section aria-label="작업" hidden={!maintenance && layout === 'desktop' && visiblePane === 'chat'} className={cn('task-pane flex min-h-0 min-w-0 flex-col', maintenance && 'order-2')}>
        <header className="flex h-11 shrink-0 items-center gap-3 border-b border-border bg-card px-5">
          <h2 className="min-w-0 truncate font-heading text-[14px] font-semibold">
            {task?.name ?? other?.name ?? '작업'}
          </h2>
          {(task || other) && (
            <span className="flex shrink-0 gap-1.5 text-[.8125rem]">
              {(task?.pr ?? other?.pr) && <span className="text-muted-foreground">#{task?.pr ?? other?.pr}</span>}
              {(task?.round || other?.round) ? <span className="text-muted-foreground">R{task?.round || other?.round}</span> : null}
              <GateOr gate={task?.gate} className={TONE[task?.spec ? task.phase : 'none']}>{spec ? shownState(spec.state, !!row && turning(row.path, spec)) : other ? other.line : '명세 없음'}</GateOr>
            </span>
          )}
          {!task && !other && <span className="truncate text-[12.5px] text-faint">작업 목록에서 선택하세요</span>}
          {tidy && (
            <Btn className="ml-auto" onClick={() => void remove(row!.path)}
              title="작업트리와 브랜치를 지운다. 브랜치의 변경은 원본 HEAD 에 다 있다">
              작업트리 정리
            </Btn>
          )}
          {maintenance && <Btn tone="ghost" className={cn('shrink-0', !tidy && 'ml-auto')} aria-expanded={drawer}
            title="위키 · 지도 · 앱 구조 · 스위트, 그리고 명세 작성 대화" onClick={() => setDrawer((open) => !open)}>
            {drawer ? '참고 닫기' : '참고 ▸'}</Btn>}
        </header>
        {maintenance && spec && <TaskStages spec={spec} />}
        {maintenance && !task && !other && <NoTask />}
        {row && <div className="task-changes shrink-0 min-h-0 overflow-y-auto max-h-[45dvh]">
          <LiveChanges key={`${row.path}:${row.branch}`} path={row.path} busy={busy(row.path)}
            turn={work.turns[row.path]?.at(-1)?.turn} />
        </div>}
        <div role="tablist" aria-label="작업 면" className="task-view-tabs">
          {TABS.map((t) => (
            <button key={t.id} type="button" role="tab" aria-selected={tab === t.id} onClick={() => pick(t.id)}>
              {t.label}
              {t.id === 'agent' && waiting && <span className="size-1.5 rounded-full bg-wait" title="승인을 기다린다" />}
            </button>
          ))}
          {tab === 'agent' && <div className="work-usage">
            <span aria-label="선택한 작업 모델">{choice.model === 'claude:default' ? 'Claude 기본' : options?.models.find(m => m.id === choice.model)?.label || choice.model}</span>
            <TokenUsage model={choice.model} path={choice.model ? row?.path : undefined} />
            {row && eligibleTurn && lastTurn && <Btn tone="danger" onClick={() => work.stop(path,lastTurn).catch(e => setFault(String(e)))}>멈춤</Btn>}
          </div>}
        </div>
        <div className="flex min-h-0 flex-1">
          <div className="min-w-0 flex-1">
            {tab === 'agent' && (
              <Agent
                key={conversation + path}
                row={row}
                turns={(path && work.turns[path]) || []}
                options={options}
                choice={choice}
                pinned={!!pinned}
                foreign={foreign}
                reading={reading}
                draftKey={'agent:' + conversation}
                setup={spec?.pr && <SetupCard key={setupKey} spec={spec} options={options} settings={loopSettings}
                  onSettings={s => saveModels(s, setupKey)} modelSaving={modelSave === null}
                  saveError={modelSave?.card === setupKey ? modelSave.error : ''}
                  onChanged={() => {
                    if (modelSave?.card === setupKey) setModelSaves(prev => ({ ...prev, [spec.repo]: undefined }))
                    reviewChanged()
                  }} />}
                on={on}
                progressOn={full}
                onChoice={setChoice}
                onSend={order}
                onAnswer={(turn, id, allow, scope, answers, picks) => work.answer(path, turn, id, allow, scope, answers, picks)}
                onSteer={(turn, text) => void work.steer(path, turn, text)}
                queued={work.queued[path]}
                onQueue={(turn, text) => void work.queue(path, turn, text, choice, sender)}
                // A shared checkout's refusals are each its sender's, by spec in either project's rail; `at` keeps
                // the place in the path's list.
                refused={(work.refused[path] ?? []).map((r, at) => ({ ...r, at })).filter((r) => !r.from || r.from === sender)}
                onDismiss={(at) => work.dismiss(path, at)}
                onUnqueue={() => work.unqueue(path).catch((err) => setFault(String(err)))}
                rules={(path && work.rules[path]?.list) || []}
                onClearRules={() => work.clearRules(path).catch((err) => setFault(String(err)))}
                onReset={(keep) => work.reset(path, keep)}
                onPeek={showPeek}
              />
            )}
            {tab === 'review' && (
              <Review key={spec ? choiceOf(spec) : ''} spec={spec} repo={owning?.repo ?? ''} on={on} progressOn={full} options={options}
                choice={valid(spec?.cell?.model ? choices[choiceOf(spec)] : choice)}
                settings={loopSettings} modelSaving={modelSaves[owning?.repo ?? ''] === null}
                onPeek={showPeek} onChanged={() => {
                reviewChanged()
                refresh()
              }} />
            )}
            {/* Kept mounted: leaving the tab must not end the shell. */}
            <div className={cn('h-full', tab !== 'terminal' && 'hidden')}>
              <Terminal cwd={path} theme={theme} on={full} locked={foreign} />
            </div>
          </div>
          {peek && <Peek data={peek.data} error={peek.error} note={peek.data?.revision && `리뷰 커밋 ${peek.data.revision.slice(0, 7)}`}
            onClose={closePeek} />}
        </div>
      </section>

      <nav data-ui-shell="bottom-nav" aria-label="화면" className="mobile-navigation hidden border-t border-border bg-card">
        {([
          ['tasks', '작업 목록', '목록', List], ['chat', '대화', '대화', MessagesSquare],
          ['task', '선택한 작업', '작업', ClipboardList], ['review', '리뷰', '리뷰', ShieldCheck],
          ['map', '지도', '지도', MapIcon], ['architecture', '앱 구조', '구조', Network], ['suite', '스위트', '스위트', History],
        ] as const).map(([id, label, short, Icon]) => {
          const current = mobilePane === 'chat' ? view : mobilePane === 'task' && tab === 'review' ? 'review' : mobilePane
          return <button key={id} aria-label={label} aria-pressed={current === id} onClick={() => {
            if (id === 'tasks') setMobilePane('tasks')
            else if (id === 'task' || id === 'review') {
              pick(id === 'review' ? 'review' : 'agent')
              setMobilePane('task')
            } else navigate(id)
          }}><Icon size={19} />{short}{id === 'task' && waiting && <span title="승인 대기">●</span>}</button>
        })}
      </nav>
      {intake && <ProblemIntake onClose={() => setIntake(false)} onSeed={(text) => intakeSeed(text, 'problem')} />}

    </div>
  )
}
