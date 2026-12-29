import type { Attachment } from '@/lib/attachments'
import { useCallback, useEffect, useRef, useState } from 'react'
import { BookOpen, ChevronDown, Eraser, Layers, ListPlus, PanelsTopLeft } from 'lucide-react'
import { useMobileLayout } from '@/lib/mobile'
import { Blocks } from '@/components/Blocks'
import type { BlockProps } from '@/components/Blocks'
import { Composer } from '@/components/Composer'
import { useAutoScroll } from '@/lib/scroll'
import { Btn, ClearAsk } from '@/components/Modal'
import { Peek } from '@/components/Peek'
import { RefactorSurvey } from '@/components/Refactor'
import type { RefactorMode } from '@/components/Refactor'
import { Stream } from '@/components/Stream'
import { Picker, Toolbar } from '@/components/Toolbar'
import { UiSurvey, type WorkerChoices } from '@/components/UiImprove'
import * as api from '@/lib/api'
import type { Block, Channel, Ev, Kind, Options, Peek as PeekData, RunSummary, Spec, Tokens, Turn, Verification } from '@/lib/api'
import { cn } from '@/lib/utils'

export type Msg = {
  attachments?: Attachment[]
  role: 'user' | 'assistant' | 'result'
  text: string
  blocks?: Block[]
  tools: string[]
  hits?: string[]
  source?: string
  ms?: number
  cost?: number
  tokens?: Tokens
  model?: string
  sessionId?: string
  marked?: Kind
  error?: string
  verification?: Verification
  pending?: boolean
  simpleText?: string
  simpleError?: string
  simplePending?: boolean
  simpleMs?: number
  simpleCost?: number
  /** The run behind this answer, where it is, and the last event seen. */
  runId?: string
  stage?: string
  seq?: number
  cancelled?: boolean
}

/** One event of a run onto the answer it is building. */
function onto(m: Msg, ev: Ev): Msg {
  const at = { ...m, runId: ev.run_id ?? m.runId, seq: ev.seq ?? m.seq }
  switch (ev.kind) {
    case 'hits': return { ...at, hits: ev.pages ?? [] }
    case 'delta': return { ...at, text: at.text + ev.text }
    case 'tool': return { ...at, tools: [...at.tools, ev.text] }
    case 'step': return { ...at, stage: ev.stage }
    // The final body is the server's copy. A missed chunk is corrected right here.
    case 'done': return { ...at, text: ev.text || at.text, ms: ev.ms, cost: ev.cost_usd, tokens: ev.tokens,
      model: ev.model, sessionId: ev.session_id, verification: ev.verification, pending: false }
    case 'cancelled': return { ...at, cancelled: true, error: ev.text, pending: false, simplePending: false }
    case 'error': return { ...at, error: ev.text, pending: false }
    case 'blocks': return { ...at, blocks: ev.blocks }
    case 'simple_start': return { ...at, simpleText: '', simplePending: true }
    case 'simple_delta': return { ...at, simpleText: (at.simpleText ?? '') + ev.text }
    case 'simple_done': return { ...at, simpleText: ev.text, simplePending: false, simpleMs: ev.ms, simpleCost: ev.cost_usd }
    case 'simple_error': return { ...at, simpleText: '', simpleError: ev.text, simplePending: false }
  }
  return at
}

/** A recorded row as the screen shows it. */
const toMsg = (r: Turn): Msg => ({ role: r.role, attachments: r.attachments, text: r.said ?? r.text, blocks: r.blocks,
  tools: [], source: r.source, error: r.error, verification: r.verification,
  ms: r.ms, cost: r.cost_usd, model: r.model, sessionId: r.session_id, tokens: r.tokens,
  simpleText: r.simple_text, simpleError: r.simple_error,
  simpleMs: r.simple_meta?.ms, simpleCost: r.simple_meta?.cost_usd, runId: r.run_id,
  cancelled: r.cancelled })

const STALE: Record<string, string> = {
  changed: '이 파일은 답이 근거로 읽은 뒤 바뀌었다 — 지금 파일을 보인다. 답이 본 판은 ‘근거와 판단 보기’의 영어 스냅숏뿐이다',
  missing: '이 파일은 답이 근거로 읽은 뒤 지워졌다 — 답이 본 판은 ‘근거와 판단 보기’의 영어 스냅숏뿐이다',
  unreadable: '이 파일을 지금 읽지 못한다 — 답이 본 판은 ‘근거와 판단 보기’의 영어 스냅숏뿐이다',
}

/** Text put in one focus's box from outside — the map's "ask about this
 *  document". A new object each time, so the same text twice still lands. */
export type Seed = { focus: string; text: string; kind?: api.Intake }

/** The maintenance window's focuses: write the spec an entrance opened, or ask the wiki. */
const MAINTENANCE_FOCUS: Record<string, string> = { next: '명세 작성', wiki: '위키' }

type Props = {
  reading: Map<string, number>
  onPlan: () => void
  channels: Channel[]
  options: Options | null
  on: boolean
  active: string
  setActive: (id: string) => void
  seed: Seed | null
  onChannels: (list: Channel[]) => void
  onBusy: (busy: boolean) => void
  specs: Spec[]
  selectedSpec: Spec | null
  onSpecs: () => void
  onStart: BlockProps['onStart']
  startChoice?: BlockProps['startChoice']
  worker: WorkerChoices
  /** A plan the Plan action started: select its worktree. */
  onPlanned: (spec: Spec) => void
  /** Show a finished run's graph paths on the map. */
  onMapRun: (run: RunSummary) => void
  maintenance?: boolean
}

// What a retro candidate carries into the `next` focus when a person sends
// it somewhere: the old worktree instructions, split into the spec's goal and
// what stays out. English, because the agent reads it.
const MATERIAL: Record<'wiki' | 'claude_md', (candidate: string) => string> = {
  wiki: (c) => [
    'Turn this retro candidate into a spec.',
    "Goal: one wiki page for it, following `SCHEMA.md`'s page minimum structure, severity set by the evidence. "
      + "If the candidate names a page that already exists, climb that page's ladder instead of adding a page.",
    'Out: every file but that one page.',
    '', `Candidate: ${c}`,
  ].join('\n'),
  claude_md: (c) => [
    'Turn this retro candidate into a spec.',
    "Goal: one imperative sentence for it under the right section of this repository's `CLAUDE.md`. "
      + 'If a sentence already says it, point at that one instead.',
    'Out: every file but `CLAUDE.md`; no `CLAUDE.md` or no right place means stop and say so.',
    '', `Candidate: ${c}`,
  ].join('\n'),
}

/** The documentation a question searches (reliability PR 3). `all` sends no
 *  scope: every audience, as before. Shared rules answer every scope. */
const SCOPES = [
  { value: 'all', label: '모든 문서', note: '범위를 좁히지 않는다' },
  { value: 'product', label: '제품 유지보수', note: '개발·구조 문서' },
  { value: 'hooks', label: '훅 연결', note: '설치·연결 문서' },
  { value: 'jev', label: 'Jev 유지보수', note: 'Jev 안내와 계획' },
]

/** The middle pane's conversation: ask the wiki under one focus, read the
 *  grounds, and settle the next task into a spec. */
export function Query({ active, setActive, onPlan, channels, options, on, seed, onChannels, onBusy, specs, selectedSpec, onSpecs, onStart, startChoice, worker, onPlanned,
  onMapRun, reading, maintenance = false }: Props) {
  const mobile = useMobileLayout() !== 'desktop'
  const [scope, setScope] = useState('all')
  const [typed, setTyped] = useState<{ text: string } | null>(null)
  const [askAboutUi, setAskAboutUi] = useState(false)
  // The entrance the spec conversation was opened through: every spec it writes carries it.
  const [kind, setKind] = useState<api.Intake | null>(null)
  useEffect(() => {
    if (!seed) return
    setActive(seed.focus)
    setTyped({ text: seed.text })
    if (seed.focus === 'ui') setAskAboutUi(true)
    if (seed.focus === 'next') setKind(seed.kind ?? null)
  }, [seed])
  const shown = maintenance ? channels.filter((c) => c.id in MAINTENANCE_FOCUS) : channels
  const [messages, setMessages] = useState<Msg[]>([])
  const [legacy, setLegacy] = useState<api.Turn[]>([])
  const [configuring, setConfiguring] = useState(false)
  const selectedRepo = channels[0]?.repo ?? ''
  // Which focuses are answering. One global boolean would block every other
  // focus while one answers — the `#위키` composer really did lock up that way.
  // Each is kept by project and focus: a run of the project left behind never
  // lands in, or blocks, the one selected now.
  const [busyOn, setBusyOn] = useState<string[]>([])
  const inFlight = useRef(new Map<string, Msg>())
  const slot = useCallback((cid: string) => `${selectedRepo}\u0000${cid}`, [selectedRepo])
  const { viewport, follow: autoScroll, setFollow } = useAutoScroll(reading, slot(active))
  // The conversation on screen, for a late event to check against.
  const slotRef = useRef('')
  useEffect(() => {
    slotRef.current = slot(active)
  }, [slot, active])
  const [fault, setFault] = useState('')
  const [note, setNote] = useState('')
  const [peek, setPeek] = useState<{ data: PeekData | null; error?: string; note?: string; where?: string } | null>(null)

  useEffect(() => onBusy(busyOn.length > 0 || configuring), [busyOn, configuring, onBusy])

  /** Put one run's events onto a new answer at the end of `cid`'s list.
   *  `attach`: the question is already on screen (a reattach), so no user row. */
  const follow = useCallback(
    async (cid: string, stream: (onEvent: (ev: Ev) => void) => Promise<void>, attach = false, said = '') => {
      const key = slot(cid)
      if (inFlight.current.has(key)) return
      const placeholder: Msg = { role: 'assistant', text: '', tools: [], pending: true }
      inFlight.current.set(key, placeholder)
      setBusyOn((prev) => [...prev, key])
      setFault('')
      setMessages((prev) => attach ? [...prev, placeholder]
        : [...prev, { role: 'user', text: said, tools: [] }, placeholder])

      // Switching focus or project mid-stream leaves the list on screen
      // belonging to another conversation, and appending a chunk onto it
      // corrupts that one. A clear empties the list, so nothing matches
      // either. The server records it, so coming back restores it.
      const patch = (fn: (m: Msg) => Msg) => {
        const previous = inFlight.current.get(key)!
        const nextMessage = fn(previous)
        inFlight.current.set(key, nextMessage)
        setMessages((prev) => {
          if (slotRef.current !== key || prev.at(-1) !== previous) return prev
          const next = [...prev]
          next[next.length - 1] = nextMessage
          return next
        })
      }

      try {
        await stream((ev) => {
          patch((m) => onto(m, ev))
          if (ev.kind === 'blocks' && ev.blocks?.some((b) => b.name === 'spec')) onSpecs()
        })
        // A stream that dropped without an end still leaves no spinner.
        patch((m) => (m.pending ? { ...m, pending: false, error: m.error ?? '연결이 끊겼다. 새로 고치면 이어 본다' } : m))
      } catch (err) {
        patch((m) => m.simplePending
          ? ({ ...m, simpleText: '', simpleError: String(err), simplePending: false })
          : ({ ...m, error: String(err), pending: false }))
      } finally {
        inFlight.current.delete(key)
        setBusyOn((prev) => prev.filter((id) => id !== key))
        api.getChannels().then(onChannels).catch(() => {})
        window.dispatchEvent(new CustomEvent('conversation-changed', { detail: cid }))
      }
    },
    [slot, onChannels, onSpecs],
  )

  // Switching focus restores that focus's record. The server holds the
  // process, so there is nothing for the screen to remember.
  //
  // Three guards. A further switch discards this one (`stale`), a clear
  // since it was asked discards it too (`clears`), and a record arriving
  // after the person has typed something does not overwrite it.
  const clears = useRef(0)
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    const changed = (event: Event) => {
      if (event instanceof CustomEvent && event.detail !== active) return
      setRevision((n) => n + 1)
    }
    window.addEventListener('conversation-changed', changed)
    window.addEventListener('server-resync', changed)
    window.addEventListener('focus', changed)
    return () => {
      window.removeEventListener('conversation-changed', changed)
      window.removeEventListener('server-resync', changed)
      window.removeEventListener('focus', changed)
    }
  }, [active])
  useEffect(() => {
    setMessages([])
    setLegacy([])
    setNote('')
    setPeek(null)
  }, [active, selectedRepo])
  useEffect(() => {
    if (!active || !selectedRepo) return
    let stale = false
    const asked = clears.current
    api
      .getLog(active)
      .then((rows) => {
        if (stale || asked !== clears.current) return
        const restored = rows.map(toMsg)
        const live = inFlight.current.get(slot(active))
        // The question's row carries the run id too: only a recorded answer
        // of this run means the stream has nothing left to show.
        if (live && !restored.some((m) => m.role !== 'user' && m.runId && m.runId === live.runId)) restored.push(live)
        // Never replace an answer this client is streaming. Its completion
        // invalidates the record again, so updates received meanwhile land.
        setMessages((prev) => live && prev.at(-1) === live ? prev : restored)
        // A question still running with no screen on it — the page reloaded,
        // or another window asked: follow it from its first event.
        if (!live && restored.at(-1)?.role === 'user') {
          api.getKnowledge().then(({ runs }) => {
            const run = runs.find((r) => r.focus === active)
            if (stale || asked !== clears.current || inFlight.current.has(slot(active))) return
            if (run) return void follow(active, (onEvent) => api.runEvents(run.run_id, -1, onEvent), true)
            // It ended between the two reads: its answer is in the record now.
            api.getLog(active).then((again) => {
              if (stale || asked !== clears.current) return
              setMessages((prev) => (prev === restored ? again.map(toMsg) : prev))
            }).catch(() => {})
          }).catch(() => {})
        }
      })
      .catch(() => !stale && setFault('기록을 못 읽었다'))
    api.getLog(active, true).then((rows) => !stale && setLegacy(rows))
      .catch(() => !stale && setFault('이전 기록을 못 읽었다'))
    return () => {
      stale = true
    }
  }, [active, selectedRepo, slot, follow, revision])

  const send = useCallback(
    (text: string, propose = false) => {
      const cid = active
      const audiences = scope === 'all' ? null : [scope as api.Audience]
      return follow(cid, (onEvent) => api.say(cid, text, onEvent, propose, audiences, cid === 'next' ? kind : null),
        false, propose ? '(후보 요청)' : text)
    },
    [active, follow, scope, kind],
  )

  const stop = useCallback((runId: string) => {
    api.cancelRun(runId).catch((err) => setFault(String(err instanceof Error ? err.message : err)))
  }, [])

  const here = channels.find((c) => c.id === active)
  const busy = busyOn.includes(slot(active)) || configuring
  // Result rows (a pull request opened or merged) land here too, so the button stays after the focus fills.
  const propose = (
    <Btn tone="primary" disabled={busy || !here?.model} onClick={() => void send('', true)}
      title="계획의 남은 행, 열린 PR, 최근 결정, 경고를 모아 다음 작업 후보를 낸다">후보 내기</Btn>
  )
  const latestSpec = new Map(messages.flatMap((m) => (m.blocks ?? [])
    .flatMap((b) => b.name === 'spec' && 'id' in b ? [[b.id, m] as const] : [])))
  // Every card, refactoring included, starts on the work model, not this conversation's.
  const start = onStart

  const apply = useCallback(
    async (cfg: { model?: string; effort?: string; refactor_mode?: RefactorMode }) => {
      if (!here) return
      setFault('')
      setConfiguring(true)
      try {
        // Only the mode picker sends a mode: a model change from a window that has not seen another window's
        // new mode and survey would otherwise put the old mode back and release that survey's pin.
        const { kept } = await api.setConfig(active, { repo: here.repo, ...cfg })
        onChannels(await api.getChannels())
        if (!kept) {
          setFollow(true)
          setMessages([])
        }
        const message = !kept ? '새 대화를 시작했습니다. 이전 기록은 그대로 남아 있습니다.'
          : cfg.refactor_mode && cfg.refactor_mode !== here.refactor_mode ? '모드를 바꿨다. 대화는 이어지고, 이전 모드의 시작 전 명세는 이 모드로 다시 조사해야 시작할 수 있다.'
          : '다음 질문부터 새 설정을 적용합니다. 지금까지의 대화는 이어집니다.'
        setNote(active === 'next' ? message + ' 이 프로젝트의 기존 일반 작업에도 다음 명세 충돌부터 새 설정을 적용합니다.' : message)
      } catch (err) {
        setFault(String(err))
      } finally {
        setConfiguring(false)
      }
    },
    [active, here, onChannels, setFollow],
  )

  // Always asked: an empty pane is not an empty conversation — its record may
  // still be on the way, and a silent delete took it.
  const [asking, setAsking] = useState(false)
  const clear = useCallback(async (keep: api.Keep) => {
    const kept = await api.reset(active, keep)
    setFollow(true)
    clears.current++
    setMessages([])
    setNote('')
    api.getChannels().then(onChannels).catch(() => {})
    return kept
  }, [active, onChannels, setFollow])
  const wipe = useCallback(() => setAsking(true), [])

  // "That was wrong" — recorded in the census's format, together with the
  // utterance immediately before that answer.
  const markTurn = useCallback(
    async (index: number, kind: Kind) => {
      const answer = messages[index]
      const question = [...messages.slice(0, index)].reverse().find((m) => m.role === 'user')
      await api.mark(active, { kind, user_text: question?.text ?? '', assistant_text: answer?.text ?? '',
        session_id: answer?.sessionId })
      setMessages((prev) => prev.map((m, i) => (i === index ? { ...m, marked: kind } : m)))
    },
    [active, messages],
  )

  // The candidate as written, never the overlay: a page is English, and a
  // rendering sent back would write a translation of a translation.
  const decideOne = useCallback(
    async (candidate: string, target: 'wiki' | 'claude_md' | 'drop') => {
      if (target === 'drop') return '버렸다.'
      setActive('next')
      setTyped({ text: MATERIAL[target](candidate) })
      return '다음 작업 입력칸에 넣었다. 보내면 명세로 정리한다.'
    },
    [],
  )

  // A citation of a run's answer opens the file as it is now; when that is no
  // longer the revision the run read, the drawer says so.
  const showPeek = useCallback(
    async (path: string, line: number, runId?: string) => {
      if (!here) return
      setPeek({ data: null })
      const run = runId ? api.getRun(runId).catch(() => null) : Promise.resolve(null)
      try {
        const data = await api.peek(here.repo, path, line)
        const now = (await run)?.evidence?.find((e) => e.locator.path === path)?.now
        setPeek({ data, note: now && now !== 'same' ? STALE[now] : undefined })
      } catch (err) {
        const now = (await run)?.evidence?.find((e) => e.locator.path === path)?.now
        setPeek(now && now !== 'same' ? { data: null, note: STALE[now], where: `${path}:${line}` }
          : { data: null, error: String(err) })
      }
    },
    [here],
  )

  const survey = active === 'ui' || active === 'refactor'
  const welcome = !messages.length && (active === 'wiki' || (active === 'next' && !selectedSpec))
  const FocusIcon = active === 'wiki' ? BookOpen : active === 'ui' ? PanelsTopLeft : active === 'refactor' ? Layers : ListPlus
  const focusNav = <nav aria-label="초점" className="flex min-w-0 gap-1">
    {shown.map((c) => (
      <button
        key={c.id}
        type="button"
        aria-pressed={c.id === active}
        onClick={(event) => {
          const menu = event.currentTarget.closest('details')
          if (menu) menu.open = false
          setActive(c.id)
        }}
        title={c.blurb}
        className={cn(
          'flex h-7 shrink-0 items-center gap-1.5 rounded-md px-2.5 font-heading text-[14px] font-semibold',
          c.id === active ? 'bg-secondary text-foreground' : 'text-muted-foreground hover:bg-secondary/60',
        )}
      >
        <span className={cn('size-1.5 rounded-full', c.live ? 'bg-primary' : 'bg-border')} />
        {maintenance ? MAINTENANCE_FOCUS[c.id] : c.label}
      </button>
    ))}
  </nav>
  return (
    <section data-focus={active} data-welcome={welcome} data-survey={survey} aria-label="대화" className="flex h-full min-w-0 flex-col">
      {(maintenance || mobile) && <header className="query-toolbar flex shrink-0 items-center justify-between">
        {maintenance ? focusNav : mobile && <details className="focus-picker" onKeyDown={e => {
          if (e.key === 'Escape') e.currentTarget.open = false
        }} onBlur={e => {
          if (!e.currentTarget.contains(e.relatedTarget)) e.currentTarget.open = false
        }}>
          <summary><FocusIcon />{here?.label}<ChevronDown /></summary>
          {focusNav}
        </details>}
        {maintenance && <Btn onClick={onPlan}>계획</Btn>}
      </header>}

      {fault && (
        <div role="alert" className="border-b border-destructive/30 bg-destructive/10 px-5 py-2 text-[12.5px] text-destructive">
          {fault}
        </div>
      )}
      {note && (
        <div className="border-b border-border bg-secondary px-5 py-2 text-[12.5px] text-muted-foreground">{note}</div>
      )}
      {legacy.length > 0 && (
        <details key={active} className="max-h-64 overflow-auto border-b border-border px-5 py-2 text-xs">
          <summary className="cursor-pointer">프로젝트 미분류 이전 기록 ({legacy.length}개)</summary>
          {legacy.map((row, i) => <pre key={i} className="my-3 whitespace-pre-wrap">{row.role === 'user' ? '나' : '답'}: {row.text}</pre>)}
        </details>
      )}

      <div className="query-content flex min-h-0 flex-1">
        <div className="query-column flex min-w-0 flex-1 flex-col">
          <Stream scope={active} wide={survey} stream={viewport} follow={autoScroll}
            intro={active === 'refactor' && here && <RefactorSurvey key={here.repo} repo={here.repo}
              mode={here.refactor_mode ?? 'preserve'} generation={here.refactor_generation ?? 0}
              options={options} korean={on} busy={busy} onSpecs={onSpecs}
              onPinned={() => void api.getChannels().then(onChannels).catch(() => {})}
              onMode={(mode: RefactorMode) => void apply({ refactor_mode: mode })} />
              || active === 'ui' && here && <UiSurvey worker={worker} key={here.repo} repo={here.repo} korean={on} busy={busy}
                options={options} onSpecs={onSpecs}
                onOpen={(sid) => { const spec = specs.find((s) => s.id === sid); if (spec) onPlanned(spec) }} />}
            after={active === 'refactor' && here && <div aria-label="리팩터링 명세" className="space-y-3">
              {specs.filter((s) => s.repo === here.repo && s.refactor?.survey && s.refactor.mode === (here.refactor_mode ?? 'preserve')
                && !messages.some((m) => m.blocks?.some((b) => b.name === 'spec' && 'id' in b && b.id === s.id)))
                .map((s) => <Blocks key={s.id} blocks={[{ name: 'spec', id: s.id }]}
                  specs={specs} korean={on} busy={busy} refactorMode={here.refactor_mode ?? 'preserve'}
                  refactorGeneration={here.refactor_generation} options={options}
                  onSay={(text) => void send(text)} onSpecs={onSpecs} onStart={start} />)}
            </div> || active === 'next' && messages.length > 0 && propose}
            messages={active === 'next' && selectedSpec && !selectedSpec.refactor?.mode && !messages.some((m) => m.blocks?.some((b) => b.name === 'spec' && 'id' in b && b.id === selectedSpec.id))
              ? [...messages, { role: 'assistant', text: '', tools: [], blocks: [{ name: 'spec', id: selectedSpec.id }] }]
              : messages}
            korean={on}
            remote={here?.remote ?? ''}
            onPeek={showPeek}
            onDecide={active === 'retro' ? decideOne : undefined}
            onMark={markTurn}
            onStop={stop}
            onMapRun={onMapRun}
            blocks={active === 'next' || active === 'refactor' ? (m) => (
              <Blocks blocks={(m.blocks ?? []).filter((b) => active !== 'refactor' || b.name !== 'spec'
                || !('id' in b) || latestSpec.get(b.id) === m)} specs={specs} korean={on} busy={busy}
                refactorMode={active === 'refactor' ? here?.refactor_mode ?? 'preserve' : undefined}
                refactorGeneration={here?.refactor_generation} options={options}
                onSay={(text) => void send(text)} onSpecs={onSpecs} onStart={start} startChoice={startChoice} />
            ) : undefined}
            empty={welcome ? <div className="welcome"><h2>{active === 'next' ? '새 작업' : '위키에 물어라'}<span className="text-primary">.</span></h2>
              {active === 'next' && propose}</div> : active === 'next' ? propose : active === 'refactor' || active === 'ui' ? <span /> : undefined}
          />
          {active === 'ui' && !maintenance && !busy && <Btn className="ui-chat-toggle mx-auto my-1" tone="ghost"
            aria-expanded={askAboutUi} onClick={() => setAskAboutUi(!askAboutUi)}>
            {askAboutUi ? '대화 접기' : '대화로 질문하기'}</Btn>}
          <Composer draftKey={slot(active)} model={here?.model_name || here?.model}
            follow={autoScroll} setFollow={setFollow}
            scope={!maintenance && <Picker label="문서 범위" hideLabel width="w-32" items={SCOPES} value={scope} disabled={busy}
              onPick={(v) => setScope(v ?? 'all')} />}
            controls={<Btn tone="ghost" className="px-1.5" onClick={wipe} disabled={busy} aria-label="문맥 비우기"
              title="문맥 비우기 — 이 초점의 대화를 새로 시작한다. 지금 대화는 메모리로 남기거나 지운다">
              <Eraser className="size-4" /><span>문맥 비우기</span>
            </Btn>}
            selector={here && <span className="contents" title={here.refactor_pinned ? '이 모드의 조사를 시작할 때 고른 조사 모델 — 모드를 바꾸면 풀린다' : undefined}>
              <Toolbar value={here} options={options} busy={busy || !!here.refactor_pinned} onChange={apply} /></span>} key={slot(active)} busy={busy} disabled={!here?.model}
            placeholder={!here?.model ? '대화 모델을 먼저 선택하세요' : survey ? `${here.label}에 관해 질문하세요` : undefined}
            onSend={(text) => send(text)} seed={typed} />
          {welcome && <p className="shortcuts"><kbd>Enter</kbd> 보내기 <i /> <kbd>Shift + Enter</kbd> 줄바꿈</p>}
        </div>
        {peek && <Peek data={peek.data} error={peek.error} note={peek.note} where={peek.where} onClose={() => setPeek(null)} />}
      </div>
      {asking && <ClearAsk onClear={clear} onClose={(said) => {
        setAsking(false)
        if (said) setNote(said)
      }} />}
    </section>
  )
}
