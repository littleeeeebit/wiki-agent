import { useCallback, useEffect, useRef, useState } from 'react'
import * as api from '@/lib/api'
import type { AnsweredBy, ChoiceQuestion, Rule, Tokens, WorkEv, WorkStep } from '@/lib/api'

const CHOICES = /^```choices[ \t]*\r?\n([\s\S]*?)^```[ \t]*$\n?/m

const filled = (v: unknown) => typeof v === 'string' && v.trim() !== ''
const optional = (v: unknown, type: string) => v === undefined || typeof v === type

/** One question as `specs._shape` accepts it: what the screen draws reads only these fields. */
function asked(q: unknown): boolean {
  if (!q || typeof q !== 'object' || 'questions' in q) return false
  const { question, options, header, multi } = q as Record<string, unknown>
  return filled(question) && optional(header, 'string') && optional(multi, 'boolean')
    && Array.isArray(options) && options.length > 0 && options.every((o) => o && typeof o === 'object'
      && filled(o.label) && optional(o.note, 'string') && optional(o.preview, 'string'))
}

/** Codex and Gemini end the turn with choices. Leave malformed blocks visible as text. */
export function choicesOf(text: string): [string, ChoiceQuestion | { questions: ChoiceQuestion[] } | null] {
  const m = CHOICES.exec(text)
  if (!m) return [text, null]
  try {
    const value = JSON.parse(m[1])
    const ok = value && typeof value === 'object' && !Array.isArray(value) && ('questions' in value
      ? Array.isArray(value.questions) && value.questions.length > 0 && value.questions.every(asked)
      : asked(value))
    return ok ? [text.replace(m[0], '').trimEnd(), value] : [text, null]
  } catch {
    return [text, null]
  }
}

/** What happened inside one agent turn, in order. Commands and approvals
 *  retain their originals; completed progress gets the Korean overlay. */
export type Step =
  | { kind: 'compaction'; text: string; phase?: 'started' | 'completed'; pre_tokens?: number }
  /** `item`: the command whose streamed output this is; its next output joins it. `diff`: a file edit's lines. */
  | { kind: 'tool'; text: string; command?: boolean; item?: string; diff?: string }
  | { kind: 'progress'; text: string }
  /** What the person said into the turn while it ran. */
  | { kind: 'said'; text: string }
  /** A hook that said something; `context` is what it put in, live turns only. */
  | { kind: 'hook'; text: string; context?: string }
  | {
      kind: 'approval'
      text: string
      id: string
      tool: string
      input: Record<string, unknown>
      /** Can "allow for this session" cover it. */
      session?: boolean
      answer?: boolean
      by?: AnsweredBy
      /** A question's answers, one per question. */
      answers?: string[]
      sending?: boolean
      error?: string
    }

export type Turn = {
  attachments?: import('./attachments').Attachment[]
  key: number
  role: 'user' | 'assistant'
  text: string
  steps: Step[]
  sessionId?: string
  /** The server's id for this turn, once an event named it. */
  turn?: string
  /** A record row's server turn: what a window's own copy of the same send is matched against. */
  record?: string
  /** A replay's log read, by request number: a newer accepted read that names no such turn ends it. */
  from?: number
  /** Until the server's run ends — not at the answer: the gate runs after it,
   *  still holding the worktree. */
  pending?: boolean
  /** How many steps stood when the answer came. Later ones — the gate — ran
   *  after it. */
  answered?: number
  /** When the latest event came, in ms, and what it was: the clock on the
   *  running marker counts from it. */
  since?: number
  latest?: 'step' | 'text'
  error?: string
  ms?: number
  cost?: number
  model?: string
  tokens?: Tokens
}

export type Rules = { session: string; list: Rule[] }

export type AnswerTurn = (turn: Turn, id: string, allow: boolean, scope?: 'once' | 'session', answers?: string[],
  picks?: (number[] | null)[]) => void

export function useTurnAnswer(path: string, answer: ReturnType<typeof useWork>['answer']) {
  return useCallback<AnswerTurn>((...args) => answer(path, ...args), [answer, path])
}

let seq = 0

type Stream = (receive: (event: WorkEv) => void) => Promise<'gone' | void>

// Accept ids and sequence numbers immediately for reattachment. Only the React updates wait.
async function readStream(open: Stream, accept: (event: WorkEv) => boolean,
  commit: (events: WorkEv[]) => void, signal?: AbortSignal) {
  let queued: WorkEv[] = []
  let timer: number | undefined
  function flush() {
    window.clearTimeout(timer)
    timer = undefined
    if (!queued.length) return
    const events = queued
    queued = []
    commit(events)
  }
  signal?.addEventListener('abort', flush)
  try {
    return await open((ev) => {
      if (!accept(ev)) return
      queued.push(ev)
      if (ev.kind === 'delta' || ev.kind === 'progress' || ev.kind === 'tool') {
        timer ??= window.setTimeout(flush, 70)
      } else flush()   // approvals, answers and terminal events follow their preceding steps immediately
    })
  } finally {
    signal?.removeEventListener('abort', flush)
    flush()
  }
}

/** Independent review events share the work event format, but never its session. */
export function useReview(repo: string, id: string) {
  const [turns, setTurns] = useState<Turn[]>([])
  useEffect(() => {
    if (!repo || !id) return
    let alive = true
    let stream: AbortController | undefined
    let generation = 0
    async function load() {
      const ticket = ++generation
      stream?.abort()
      try {
        const found = await api.reviewLog(id, repo)
        if (!alive || ticket !== generation) return
        const past = found.rows.map((r) => ({ ...r, key: ++seq, steps: (r.steps ?? []).map(restored) }))
        const run = found.running
        const live: Turn | null = run ? { key: ++seq, role: 'assistant', text: '', steps: [], pending: true,
          turn: run.turn, sessionId: run.session_id } : null
        setTurns([...past, ...(live ? [live] : [])])
        if (!run || !live) return
        const control = new AbortController()
        stream = control
        let after = -1
        let ended = false
        const accept = (ev: WorkEv) => {
          if (!alive || ticket !== generation || (ev.turn && ev.turn !== run.turn)
            || (ev.seq !== undefined && ev.seq <= after)) return false
          after = ev.seq ?? after
          if (ev.kind === 'done' || ev.kind === 'error') ended = true
          return true
        }
        const read = () => readStream((on) => api.reviewEvents(id, repo, run.turn, after, control.signal, on),
          accept, (events) => setTurns((all) => all.map((t) => t.key === live.key ? events.reduce(apply, t) : t)), control.signal)
        // A cut connection gets one reattach from the last accepted event.
        let gone = false
        let cut = false
        try {
          gone = (await read()) === 'gone'
        } catch {
          if (control.signal.aborted) return
          cut = true
        }
        if ((cut || !ended) && !gone) {
          gone = (await read()) === 'gone'
        }
        if (gone && alive && ticket === generation) {
          void load()
          return
        }
        if (alive && ticket === generation) setTurns((all) => all.map((t) => t.key !== live.key ? t : { ...t, pending: false,
          error: t.error || (!ended ? '리뷰 스트림이 끊겼다' : undefined) }))
      } catch (err) {
        if (alive && ticket === generation) setTurns((all) => [...all.map((t) => t.pending ? { ...t, pending: false } : t), { key: ++seq, role: 'assistant', text: '',
          steps: [], error: String(err) }])
      }
    }
    const changed = (event: Event) => {
      const owner = (event as CustomEvent<{ repo: string; id: string }>).detail
      if (owner.repo === repo && owner.id === id) void load()
    }
    window.addEventListener('review-turn', changed)
    const resync = () => { void load() }
    window.addEventListener('server-resync', resync)
    void load()
    return () => {
      alive = false
      stream?.abort()
      window.removeEventListener('review-turn', changed)
      window.removeEventListener('server-resync', resync)
    }
  }, [repo, id])
  return turns
}

function restored(s: WorkStep): Step {
  if (s.kind !== 'approval') return s
  return { kind: 'approval', text: s.text, id: '', tool: s.tool, input: s.input ?? {}, by: s.by, answers: s.answers,
    answer: s.answer === 'none' ? undefined : s.answer === 'allow' }
}

/** One record row as a turn on screen. */
const fromRow = (r: api.WorkTurn): Turn => ({
  key: ++seq, role: r.role, text: r.text, attachments: r.attachments, error: r.error, ms: r.ms, cost: r.cost_usd, model: r.model,
  tokens: r.tokens, steps: (r.steps ?? []).map(restored), answered: r.answered, record: r.turn,
})

/** One event folded into its turn. */
function apply(t: Turn, ev: WorkEv): Turn {
  const m = ev.meta
  // The server's time, so a reattach that reads the buffer again still
  // counts from when the step started, not from the reread.
  t = { ...t, since: ev.ts ? ev.ts * 1000 : Date.now() }
  if (ev.kind === 'delta') return { ...t, text: t.text + ev.text, latest: 'text' }
  if (ev.kind === 'progress') {
    return { ...t, text: '', steps: [...t.steps, { kind: 'progress', text: ev.text }], latest: 'step' }
  }
  // One step per command's output since anything else came, its latest part,
  // as the record keeps it (`work.steps`): a model download's progress bar is a
  // write every moment, and a step for each redrew the whole turn for each
  // until the window stopped answering. Two commands at once keep one each.
  const item = ev.kind === 'tool' && m.tool === 'commandExecution' ? m.item_id : undefined
  if (item) {
    let i = t.steps.length - 1
    for (; i >= (t.answered ?? 0); i--) {
      const s = t.steps[i]
      if (s.kind !== 'tool' || !s.item || s.item === item) break
    }
    const s = t.steps[i]
    if (i >= (t.answered ?? 0) && s?.kind === 'tool' && s.item === item) {
      return { ...t, steps: t.steps.with(i, { ...s, text: (s.text + ev.text).slice(-4000) }), latest: 'step' }
    }
  }
  if (ev.kind === 'tool' || ev.kind === 'said') {
    return { ...t, steps: [...t.steps, { kind: ev.kind, text: ev.text,
      ...(['commandExecution', 'command_execution', 'tool_result'].includes(m.tool ?? '') ? { command: true } : {}),
      ...(item ? { item } : {}), ...(m.diff ? { diff: m.diff } : {}) }], latest: 'step' }
  }
  if (ev.kind === 'hook') {
    return { ...t, steps: [...t.steps, { kind: 'hook', text: ev.text, context: m.context }], latest: 'step' }
  }
  if (ev.kind === 'compaction') {
    return { ...t, steps: [...t.steps, { kind: 'compaction', text: ev.text, phase: m.phase, pre_tokens: m.pre_tokens }], latest: 'step' }
  }
  if (ev.kind === 'approval') {
    return { ...t, latest: 'step', steps: [...t.steps, { kind: 'approval', text: ev.text, id: String(m.id ?? ''),
      tool: String(m.tool ?? ''), input: m.input ?? {}, session: m.session,
      ...(m.by ? { by: m.by, answer: m.answer === 'allow' } : {}) }] }
  }
  if (ev.kind === 'answered') {
    return { ...t, steps: t.steps.map((s) => (s.kind === 'approval' && s.id === m.id
      ? { ...s, answer: m.allow, by: m.by, answers: m.answers, sending: false, error: undefined } : s)) }
  }
  if (ev.kind === 'done') {
    const last = t.steps.findLastIndex((s) => s.kind !== 'hook')
    const steps = t.steps[last]?.kind === 'progress' && t.steps[last]?.text === ev.text
      ? t.steps.filter((_, i) => i !== last) : t.steps
    return { ...t, steps, text: ev.text || t.text, answered: steps.length, latest: 'text', ms: m.ms, cost: m.cost_usd,
      model: m.model, tokens: m.tokens }
  }
  return { ...t, error: ev.text, pending: false }
}

/** Every worktree's agent conversation, keyed by the worktree's path.
 *
 *  Keyed by path so a stream keeps landing on its own worktree while the
 *  person looks at another. A turn is found by its `key`, never by position:
 *  a reset empties the list, and a late event then finds nothing and is
 *  dropped. Within a turn, the first event names the session and the server's
 *  turn, and an event from any other is dropped too.
 *
 *  The turn runs on the server, not in this window. A reload finds it in the
 *  record's `running` and reads its events again from the start; a cut stream
 *  picks up once after the last `seq` it saw. */
export function useWork() {
  const [turns, setTurns] = useState<Record<string, Turn[]>>({})
  const seen = useRef(turns)   // the latest turns, for a read to note which pending turns it was asked after
  useEffect(() => {
    seen.current = turns
  }, [turns])
  const [rules, setRules] = useState<Record<string, Rules>>({})
  const loading = useRef(new Set<string>())
  // Paths this window is sending to. The record's running turn is then that
  // send's own, already on screen.
  // By each send's turn key; one counts only while its turn still pends, so a send a newer read already ended
  // (`expire`) no longer holds the path while its stream drains.
  const sending = useRef(new Map<string, Set<number>>())
  // A full log read in flight for a path: a deferred refresh it already satisfies does not start another.
  // Held by request number, so a log asked before a deferral cannot settle it.
  const inflight = useRef(new Map<string, number>())
  // Each followed entry's server turn, set when its first event names it.
  const turnOf = useRef(new Map<number, string>())
  // Sends whose saved reply a full log left out for their own still-running entry.
  const shadowed = useRef(new Set<number>())
  const reload = useRef<(path: string) => void>(() => {})   // forget + load(…, true), set once both exist
  // A key the mirror does not show yet (a send just added, before its render) counts as live.
  const sendingNow = (path: string) => [...(sending.current.get(path) ?? [])].some((key) => {
    const t = (seen.current[path] ?? []).find((x) => x.key === key)
    return !t || !!t.pending
  })
  // Which worktree a path names. Removing a worktree and making one with the
  // same task name gives the same path, so a record fetched for the old one
  // and landing after `forget` would otherwise fill the new one's pane.
  const lives = useRef(new Map<string, number>())
  // An instruction written after the answer, while the gate still holds the
  // worktree: there is no turn left to steer, so the server keeps it and
  // sends it once the worktree is let go. This is only what the record says.
  const [queued, setQueued] = useState<Record<string, Pick<Turn, 'text'>>>({})
  const showQueued = useCallback((path: string, text: string | null) => {
    setQueued(({ [path]: _gone, ...rest }) => (text ? { ...rest, [path]: { text } } : rest))
  }, [])
  // An instruction the server would not keep waiting, until the person puts
  // it back or lets it go. Here, not in the pane or the box: it outlives a
  // reattach, a switch to another pane, and whatever is typed meanwhile.
  // Every one of them: each was cleared from the box when it was sent.
  const [refused, setRefused] = useState<Record<string, { text: string; reason: string; from?: string }[]>>({})
  // The server's running turn of each path, as its last log read named it: kept through a dropped stream,
  // so another task's pane on a shared checkout stays read-only until a read says the turn ended.
  const [live, setLive] = useState<Record<string, string>>({})
  const named = useCallback((path: string, running: { turn?: string } | null | undefined) => {
    setLive((all) => {
      if ((all[path] ?? '') === (running?.turn ?? '')) return all   // unchanged: no render
      const { [path]: _gone, ...rest } = all
      return running?.turn ? { ...rest, [path]: running.turn } : rest
    })
  }, [])
  /** One refused instruction by its place, or all of the path's. */
  const dismiss = useCallback((path: string, at?: number) => {
    setRefused(({ [path]: list = [], ...rest }) => {
      const left = at === undefined ? [] : list.filter((_, i) => i !== at)
      return left.length ? { ...rest, [path]: left } : rest
    })
  }, [])
  // Paths a server-started turn was announced for while this window's own
  // send still followed its turn: read again once that send lets go.
  // Each holds the log request number at deferral: only a full log asked after it accounts for the notice.
  const missed = useRef(new Map<string, number>())
  const defer = (path: string) => missed.current.set(path, logsAsked.current.get(path) ?? 0)
  // The server's turns this window already follows.
  const own = useRef(new Set<string>())
  // The reattached stream of each path's running turn. A browser keeps six
  // connections to the server, and a stream stays open until its turn ends:
  // each re-read (a resync, a switch, a server-started turn) left the last
  // one open beside the new one, until no request reached the server.
  const streams = useRef(new Map<string, AbortController>())

  const patch = useCallback((path: string, key: number, fn: (t: Turn) => Turn) => {
    setTurns((all) => {
      const list = all[path]
      const i = list?.findIndex((t) => t.key === key) ?? -1
      if (!list || i < 0) return all
      const next = [...list]
      next[i] = fn(list[i])
      return { ...all, [path]: next }
    })
  }, [])

  // A send's turn just got its id: a record that already holds its instruction makes the local copy a duplicate.
  const settle = useCallback((path: string, key: number, turn: string) => {
    setTurns((all) => {
      const list = all[path]
      const i = list?.findIndex((t) => t.key === key) ?? -1
      if (!list || i < 1 || list[i - 1].role !== 'user' || list[i - 1].record
        || !list.some((t) => t.role === 'user' && t.record === turn)) return all
      return { ...all, [path]: list.filter((_, j) => j !== i - 1) }
    })
  }, [])

  // A newer accepted read names the path's running turn (or none): a turn that was already pending, with its id,
  // when the read was asked and is not that one has ended on the server, whatever its stream still owes. A turn
  // that began after the request is left alone: the server's answer may predate it.
  // A replay a log read installed (`from`, that read's number) is as old as that read, whenever it appeared.
  // An ended turn's reply already on record (`rows`, the same read) takes its place; a turn not yet on record just
  // stops pending.
  const expire = useCallback((path: string, n: number, before: Set<string>,
    running: { turn?: string } | null | undefined, rows: api.WorkTurn[]) => {
    const over = (t: Turn) => t.pending && !!t.turn && t.turn !== running?.turn
      && (before.has(t.turn) || (t.from !== undefined && t.from < n))
    // Sends let go now, not in the render below: the caller reconciles a deferred notice right after.
    const held = sending.current.get(path)
    for (const key of [...(held ?? [])]) {
      const turn = turnOf.current.get(key)
      if (turn && turn !== running?.turn && before.has(turn)) held?.delete(key)
    }
    if (held && !held.size) sending.current.delete(path)
    setTurns((all) => {
      const list = all[path]
      if (!list?.some(over)) return all
      return { ...all, [path]: list.map((t) => {
        if (!over(t)) return t
        // A replay's stream is let go below; idempotent, and read by that replay's own end if it comes first.
        if (replays.current.has(t.key)) ended.current.add(t.key)
        sending.current.get(path)?.delete(t.key)   // an ended send no longer holds the path while its stream drains
        const saved = rows.find((r) => r.role === 'assistant' && r.turn === t.turn)
        // The saved row under a key of its own: a stream still owing events to `t.key` no longer reaches it.
        return saved ? fromRow(saved) : { ...t, pending: false }
      }) }
    })
  }, [])
  // Each live replay's own stream, by its turn's key, and the keys `expire` ended: such a stream is let go once
  // that state is committed. Its late end (a 410) would otherwise reload the path under a newer send; only its own
  // controller is touched, never a replacement's. A replay that ends by itself keeps its stream to its end.
  const replays = useRef(new Map<number, AbortController>())
  const ended = useRef(new Set<number>())
  useEffect(() => {
    for (const key of ended.current) {
      const control = replays.current.get(key)
      ended.current.delete(key)
      replays.current.delete(key)
      if (!control) continue
      control.abort()
      for (const [path, c] of streams.current) if (c === control) drop(path)
    }
  }, [turns])
  const pendingNow = (path: string) =>
    new Set((seen.current[path] ?? []).filter((t) => t.pending && t.turn).map((t) => t.turn!))

  const forget = useCallback((path: string) => {
    streams.current.get(path)?.abort()
    drop(path)
    lives.current.set(path, (lives.current.get(path) ?? 0) + 1)
    loading.current.delete(path)
    setTurns(({ [path]: _gone, ...rest }) => rest)
    setRules(({ [path]: _gone, ...rest }) => rest)
    showQueued(path, null)
    // The transcript's sends go with it: a send still draining no longer holds the path as if just added.
    sending.current.delete(path)
    // `live` stays: the last known running turn holds a shared checkout's other panes until the next read.
  }, [showQueued])

  // Work-log reads of each path, in request order: an older answer that arrives after a newer one is not applied,
  // so an idle snapshot never unlocks a checkout a later read found running.
  const logsAsked = useRef(new Map<string, number>())
  const logsShown = useRef(new Map<string, number>())
  // The running turn the newest applied read named, with its session: what a superseded `load` attaches to.
  const runs = useRef(new Map<string, { turn: string; session_id: string } | null>())
  // A reattached stream counts only while it follows the newest read's running turn (an errored replay lingers).
  const streamTurn = useRef(new Map<string, string>())
  const drop = (path: string) => streams.current.delete(path) && streamTurn.current.delete(path)
  const following = (path: string) => streams.current.has(path)
    && streamTurn.current.get(path) === runs.current.get(path)?.turn
  const asked = useCallback((path: string) => {
    const n = (logsAsked.current.get(path) ?? 0) + 1
    logsAsked.current.set(path, n)
    return Object.assign(() => {
      if (n < (logsShown.current.get(path) ?? 0)) return false
      logsShown.current.set(path, n)
      return true
    }, { n })
  }, [])

  const readRules = useCallback((path: string) => {
    const life = lives.current.get(path) ?? 0
    const latest = asked(path)
    const before = pendingNow(path)
    api.workLog(path)
      .then(({ session_id, rules: list, queued: waiting, running, rows }) => {
        if ((lives.current.get(path) ?? 0) !== life || !latest()) return
        runs.current.set(path, running ?? null)
        setRules((all) => ({ ...all, [path]: { session: session_id, list } }))
        showQueued(path, waiting)
        named(path, running)
        expire(path, latest.n, before, running, rows)
        // This read let go of the last local send: a notice deferred for it is read now, unless a stream has
        // attached since or a full log asked after the deferral is already reading it.
        const owed = missed.current.get(path)
        if (owed !== undefined && !sendingNow(path) && !following(path)
          && !((inflight.current.get(path) ?? 0) > owed)) {
          missed.current.delete(path)
          reload.current(path)
        }
      })
      .catch(() => {})
  }, [showQueued, named, asked, expire])

  /** Follow one turn's events into `key` until it ends. `first` is the
   *  stream that starts it — the instruction's own, or a reattach. */
  const follow = useCallback(async (
    path: string, key: number, first: Stream,
    known: { session?: string; turn?: string; signal?: AbortSignal } = {},
  ) => {
    let owner = known.session ?? ''
    let turn = known.turn ?? ''
    let last = -1
    let ended = false
    const accept = (ev: WorkEv) => {
      if (ev.session_id) {
        owner ||= ev.session_id
        if (ev.session_id !== owner) return false
      }
      if (ev.turn) {
        const first = !turn
        turn ||= ev.turn
        if (ev.turn !== turn) return false
        own.current.add(turn)
        if (first) {
          turnOf.current.set(key, turn)   // read synchronously by `load`, ahead of the render that shows it
          settle(path, key, turn)
        }
      }
      if (ev.seq !== undefined) {
        if (ev.seq <= last) return false
        last = ev.seq
      }
      if (ev.kind === 'done' || ev.kind === 'error') ended = true
      return true
    }
    const read = (open: Stream) => readStream(open, accept, (events) => {
      const sessionId = owner, id = turn
      patch(path, key, (t) => events.reduce<Turn>(apply, { ...t, sessionId: sessionId || t.sessionId, turn: id || t.turn }))
    }, known.signal)
    // The stream closes when the server's run ends; the answer comes before
    // that, and the gate runs between the two.
    let gone = false
    let cut = false
    try {
      gone = (await read(first)) === 'gone'
    } catch {
      cut = true
    }
    // Aborted by `forget`: the path's record is read again, with its own stream.
    if (known.signal?.aborted) return false
    // A cut stream is not the end of the turn, even after the answer: once
    // more, after the last event seen.
    if ((cut || !ended) && !gone && turn) {
      try {
        gone = (await read((on) => api.workEvents(path, turn, last, on, known.signal))) === 'gone'
        cut = false
      } catch {
        // The server itself is gone; nothing more to read.
      }
    }
    if (known.signal?.aborted) return false
    patch(path, key, (t) => (t.pending
      ? { ...t, pending: false, error: t.error
          || (gone ? '다른 턴이 시작됐다. 기록을 다시 읽는다' : cut || !ended ? '스트림이 끊겼다' : undefined) }
      : t))
    // Another CLI is another session, and its rules start empty; and what
    // waited was sent, kept for a turn the server started, or dropped by a stop.
    if (!gone) readRules(path)
    return gone
  }, [patch, readRules, settle])

  // Named, so the reload after a replaced turn calls itself, not the outer binding.
  // Resolves false when the record could not be read, for a screen that tells that from an empty one.
  const load = useCallback(function load(path: string, again = false): Promise<boolean> {
    if (!path || loading.current.has(path)) return Promise.resolve(true)
    loading.current.add(path)
    const life = lives.current.get(path) ?? 0
    const latest = asked(path)
    inflight.current.set(path, latest.n)
    return api.workLog(path)
      .finally(() => {
        if (inflight.current.get(path) === latest.n) inflight.current.delete(path)
      })
      .then(({ rows, running, rules: list, session_id, queued: waiting }) => {
        if ((lives.current.get(path) ?? 0) !== life) return true
        // Read after a deferral, and free to attach (no local send holds the path): this record accounts for its
        // notice. Under a live send the notice stays owed to that send's end.
        // Older than a recheck already applied: its transcript still predates this window's sends, so it merges as
        // ever, but the running turn to attach is the newest read's — the snapshot's may have ended or changed.
        const fresh = latest()
        if (fresh) runs.current.set(path, running ?? null)
        const now = fresh ? running : runs.current.get(path) ?? null
        // A send whose reply the record already holds has ended, and the merge below replaces its entry: it no
        // longer holds the path (its key, gone from the transcript, would otherwise count as just added). Its turn
        // comes from the event that named it, not the render. Still named running, the run is finishing: its own
        // stream keeps it, and its entry stays in place of the saved reply (one reply, its Stop kept).
        const held = sending.current.get(path)
        const finishing = now && [...(held ?? [])].some((key) => turnOf.current.get(key) === now.turn)
          ? now.turn : undefined
        // Its end reads the record once more, in case the stream fails before the reply it stands in for.
        const omits = !!finishing && rows.some((r) => r.role === 'assistant' && r.turn === finishing)
        for (const key of held ?? []) if (omits && turnOf.current.get(key) === finishing) shadowed.current.add(key)
        const saved = rows.filter((r) => !(finishing && r.role === 'assistant' && r.turn === finishing))
        const kept = new Set(saved.map((r) => r.turn && `${r.role}:${r.turn}`).filter(Boolean))
        for (const key of [...(held ?? [])]) {
          const done = turnOf.current.get(key)
          if (done && kept.has(`assistant:${done}`)) held?.delete(key)
        }
        if (held && !held.size) sending.current.delete(path)
        if ((missed.current.get(path) ?? Infinity) < latest.n && !sendingNow(path)) missed.current.delete(path)
        const past: Turn[] = saved.map(fromRow)
        if (fresh) showQueued(path, waiting)
        if (fresh) named(path, running)
        // The turn still running: its reply is not on record yet. Its events
        // are, in the server's buffer, from the first.
        const live = now && !sendingNow(path) && (fresh || !streams.current.has(path))   // not while a stream follows it
          ? { key: ++seq, role: 'assistant' as const, text: '', steps: [], pending: true,
              sessionId: now.session_id, turn: now.turn,
              from: fresh ? latest.n : logsShown.current.get(path) }   // the read whose running turn this is
          : null
        // A turn sent before the record came back stays after it, unless the record already holds it (`kept`): the
        // server can read its rows after this window's send was written, whatever order the requests went in.
        setTurns((all) => {
          const mine = all[path] ?? []
          // The stream reattached here replaces a local copy of the same turn: the last entry drives Stop.
          // Matched by the server turn, streamed (`turn`) or restored from a record row (`record`).
          const id = (t?: Turn) => t?.turn ?? t?.record
          const shown = mine.filter((t, i) => t.role === 'assistant'
            ? !(id(t) && (kept.has(`assistant:${id(t)}`) || id(t) === live?.turn))
            : !(t.record ? kept.has(`user:${t.record}`)
              : mine[i + 1]?.role === 'assistant' && id(mine[i + 1]) && kept.has(`user:${id(mine[i + 1])}`)))
          // A replacement takes its local copy's place, after the instruction that copy answered.
          const at = live ? mine.findIndex((t) => t.role === 'assistant' && t.turn === live.turn) : -1
          const before = at < 0 ? 0 : shown.filter((t) => mine.indexOf(t) < at).length
          return { ...all, [path]: [...past, ...shown.slice(0, before), ...(live ? [live] : []), ...shown.slice(before)] }
        })
        if (fresh) setRules((all) => ({ ...all, [path]: { session: session_id, list } }))
        if (live && now) {
          const control = new AbortController()
          streams.current.get(path)?.abort()
          streams.current.set(path, control)
          streamTurn.current.set(path, now.turn)
          replays.current.set(live.key, control)
          follow(path, live.key, (on) => api.workEvents(path, now.turn, -1, on, control.signal),
            { session: now.session_id, turn: now.turn, signal: control.signal })
            .then((gone) => {
              if (streams.current.get(path) === control) drop(path)
              replays.current.delete(live.key)
              const expired = ended.current.delete(live.key)   // every end clears its bookkeeping
              // A live local send owns the path now: its own end reads the record once (`missed`).
              if (gone && !control.signal.aborted && !expired && sendingNow(path)) defer(path)
              else if (gone && !control.signal.aborted && !expired) {
                forget(path)
                load(path, true)
              }
            })
        }
        return true
      })
      .catch(() => {
        if ((lives.current.get(path) ?? 0) !== life) return false
        loading.current.delete(path)
        // A reload that replaced what the pane showed (`again`), or a read that carried a deferred refresh no send
        // is left to owe: try once more. ponytail: one retry; a second failure waits for the next notice or sync.
        if (again || (missed.current.has(path) && !sendingNow(path))) {
          if (!sendingNow(path)) missed.current.delete(path)   // a live send still owes a notice deferred for it
          setTimeout(() => {
            if ((lives.current.get(path) ?? 0) === life) load(path)
          }, 1000)
        }
        return false
      })
  }, [follow, forget, showQueued, named, asked])

  const send = useCallback(
    async (path: string, text: string, choice: { model: string; effort: string }) => {
      const mine: Turn = { key: ++seq, role: 'assistant', text: '', steps: [], pending: true, since: Date.now() }
      setTurns((all) => ({
        ...all,
        [path]: [...(all[path] ?? []), { key: ++seq, role: 'user', text, steps: [] }, mine],
      }))
      sending.current.set(path, new Set([...(sending.current.get(path) ?? []), mine.key]))
      let gone = false
      try {
        gone = await follow(path, mine.key, (on) => api.workSay({ path, text, ...choice }, on))
      } catch (err) {
        patch(path, mine.key, (t) => ({ ...t, error: String(err), pending: false }))
      }
      // Each send lets go of its own key only: an older send ending while a newer one runs leaves the path to the
      // newer one, and a reload it owed waits for the last live send rather than clearing that one's turn.
      const left = sending.current.get(path)
      // Let go already — ended by a newer read (`expire`) or cleared with the transcript (`forget`): the path
      // belongs to whatever has followed since, and this late end (a 410 among them) reloads nothing over it.
      const stale = !left?.has(mine.key)
      left?.delete(mine.key)
      turnOf.current.delete(mine.key)
      const hid = shadowed.current.delete(mine.key)   // its saved reply was left out for it: read the record again
      if (!left?.size) sending.current.delete(path)
      // A full log asked after the deferral reads the record anyway: it settles the refresh (on success, in `load`)
      // without a second read that would supersede it. An older one, or a 410 now, still reloads.
      const owed = missed.current.has(path)
      const reading = owed && (inflight.current.get(path) ?? 0) > missed.current.get(path)!
      if (stale) {
        if (!sendingNow(path) && !following(path) && owed && !reading) {
          missed.current.delete(path)
          forget(path)   // a notice deferred for this send, and nothing attached since: read once now
          load(path, true)
        }
      } else if (sendingNow(path)) {
        if (gone || hid) defer(path)
      } else if (gone || hid || (owed && !reading)) {
        missed.current.delete(path)   // either reason reloads once, and settles the other
        forget(path)
        load(path, true)
      }
    },
    [follow, forget, load, patch],
  )

  /** `text` as the next instruction, which the server sends once `turn`'s
   *  run lets go of the worktree. Refused, it is never sent from here: a
   *  lost answer and a refusal look alike, and the server may already have
   *  sent it. What the server holds is read again, and the text is kept as
   *  refused for the person to act on. */
  const queue = useCallback(async (path: string, turn: Turn, text: string,
    choice: { model: string; effort: string }, from?: string) => {
    try {
      await api.workQueue({ path, turn: turn.turn ?? '', text, ...choice })
      showQueued(path, text)
    } catch (err) {
      readRules(path)
      // `from`: the task that sent it, on a checkout several share; only its pane shows the card.
      setRefused((all) => ({ ...all, [path]: [...(all[path] ?? []),
        { text, reason: err instanceof Error ? err.message : String(err), from }] }))
    }
  }, [readRules, showQueued])

  /** Refused when it no longer waits — already sent, or dropped by a stop:
   *  the refusal goes to the caller, and the card follows the server. */
  const unqueue = useCallback(async (path: string) => {
    try {
      await api.workUnqueue(path)
      showQueued(path, null)
    } catch (err) {
      readRules(path)
      throw err
    }
  }, [readRules, showQueued])

  const answer = useCallback(
    async (path: string, turn: Turn, id: string, allow: boolean, scope: 'once' | 'session' = 'once',
      answers?: string[], picks?: (number[] | null)[]) => {
      const step = (fn: (s: Extract<Step, { kind: 'approval' }>) => Step) =>
        patch(path, turn.key, (t) => ({
          ...t,
          steps: t.steps.map((s) => (s.kind === 'approval' && s.id === id ? fn(s) : s)),
        }))
      step((s) => ({ ...s, sending: true, error: undefined }))
      try {
        await api.workAnswer({ path, session_id: turn.sessionId ?? '', id, allow, scope, answers, picks })
        step((s) => ({ ...s, sending: false, answer: allow, by: 'person', answers }))
        if (scope === 'session') readRules(path)
      } catch (err) {
        step((s) => ({ ...s, sending: false, error: String(err) }))
      }
    },
    [patch, readRules],
  )

  const stop = useCallback(async (path: string, turn: Turn) => {
    if (turn.turn) await api.workStop(path, turn.turn)
  }, [])

  /** Say `text` into the running `turn`. It comes back through the turn's
   *  own events as a `said` step; a refusal is shown in its place. */
  const steer = useCallback(async (path: string, turn: Turn, text: string) => {
    try {
      if (!turn.turn) throw new Error('턴이 아직 시작되지 않았다')
      await api.workSteer(path, turn.turn, text)
    } catch (err) {
      patch(path, turn.key, (t) => ({ ...t, steps: [...t.steps,
        { kind: 'tool', text: `끼어들기 실패 · ${err instanceof Error ? err.message : err} — "${text}"` }] }))
    }
  }, [patch])

  const clearRules = useCallback(async (path: string) => {
    const mine = rules[path]
    if (!mine) return
    await api.clearRules(path, mine.session)
    setRules((all) => ({ ...all, [path]: { ...mine, list: [] } }))
  }, [rules])

  const reset = useCallback(async (path: string, keep: api.Keep) => {
    const before = streams.current.get(path)
    const kept = await api.workReset(path, keep)
    dismiss(path)
    // The server cleared the record and announced it before answering, so a read or an attachment begun
    // meanwhile may predate the clear or follow it: read once more now, after it, and keep only what that shows.
    const now = streams.current.get(path)
    if (loading.current.has(path) || (now && now !== before)) {
      forget(path)
      load(path, true)
      return kept
    }
    // A record read before the clear and landing after it would bring the
    // cleared conversation back.
    lives.current.set(path, (lives.current.get(path) ?? 0) + 1)
    sending.current.delete(path)   // as in `forget`: the cleared transcript's sends hold the path no longer
    setTurns((all) => ({ ...all, [path]: [] }))
    setRules((all) => ({ ...all, [path]: { session: '', list: [] } }))
    return kept
  }, [dismiss, forget, load])

  useEffect(() => {
    reload.current = (path) => {
      forget(path)
      load(path, true)
    }
  }, [forget, load])

  /** A turn the server started in `path` — the plan row's, a loop's. A
   *  window that already shows that worktree reads it again, which attaches
   *  to the running turn; this window's own sends are already on screen. */
  const attach = useCallback((path: string, turn?: string) => {
    if (!loading.current.has(path) || (turn && own.current.has(turn))) return
    // Announced while this window's send still follows its own turn — the
    // instruction that waited, the plan row's: read once that send lets go.
    if (sendingNow(path)) {
      defer(path)
      return
    }
    forget(path)
    load(path, true)
  }, [forget, load])

  useEffect(() => {
    const resync = () => {
      for (const path of [...loading.current]) attach(path)
    }
    const state = (event: Event) => {
      const path = (event as CustomEvent<string>).detail
      if (loading.current.has(path)) readRules(path)
    }
    // A turn the server started, or a record it wrote, in a worktree this record shows (`App` passes the feed on).
    const turned = (event: Event) => {
      const { path, turn } = (event as CustomEvent<{ path: string; turn?: string }>).detail
      attach(path, turn)
    }
    window.addEventListener('server-resync', resync)
    window.addEventListener('work-state', state)
    window.addEventListener('work-turn', turned)
    return () => {
      window.removeEventListener('server-resync', resync)
      window.removeEventListener('work-state', state)
      window.removeEventListener('work-turn', turned)
    }
  }, [attach, readRules])

  return { turns, live, recheck: readRules, rules, queued, refused, load, send, queue, unqueue, dismiss, answer, stop, steer, clearRules, reset,
    forget, attach }
}
