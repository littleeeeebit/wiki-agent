import type { Attachment } from './attachments'
// Every point of contact with the backend. Nothing else calls fetch.
import { request as fetch } from '@/lib/mobile'
import type { MapData } from '@/lib/map_types'
export type { DocNode, RuleNode, MapData } from '@/lib/map_types'
export type ArchitectureData = { revision: string; repo: string; installed: boolean; files: number | null;
  nodes: { path: string; title?: string; description: string; diagram: string;
    context?: string; constraint?: string; concern?: string; todo?: string; note?: string }[] }
export const getArchitecture = (repo: string) => get('/api/architecture', repo).then((r) => json<ArchitectureData>(r, '앱 구조'))
export const addArchitecture = (repo: string) => post('/api/architecture', undefined, 'POST', repo)
  .then((r) => json<ArchitectureData>(r, '.omm 추가'))
export const reportError = (message: string, stack = '') =>
  post('/api/errors', { message: message.slice(0, 8000), stack: stack.slice(0, 16000) }).then(() => {})
export type Channel = {
  id: string
  label: string
  blurb: string
  live: boolean
  repo: string
  remote: string
  model: string
  model_name: string
  effort: string
  refactor_mode?: RefactorMode
  refactor_generation?: number; refactor_pinned?: boolean   // a survey fixed the conversation's model for this mode
}
/** The refactoring purpose modes; `LegacyMode` only on records of the earlier workflow. */
export type RefactorMode = 'preserve' | 'simplify' | 'rework'
export type LegacyMode = 'cleanup' | 'restructure' | 'full'
export type SurveyEvidence = { path: string; symbol: string }
export type SurveyLevel = { level: 'high' | 'medium' | 'low'; why: string }
export type SurveyPipeline = {
  id: string; what: string; inputs: string; outputs: string; owns: string; change: string; low_debt_reason?: string
  links: { pipeline: string; how: string }[]; misplaced: { what: string; evidence: SurveyEvidence[] }[]
  debts: { kind: string; summary: string; evidence: SurveyEvidence[]; scope: string; size: SurveyLevel
    difficulty: SurveyLevel; risk: SurveyLevel; if_left: string }[]
  checked: string[]; unchecked: string[]
}
/** A survey spec as the survey wrote it (`refactor_survey.spec_shape`). */
export type SurveySpec = {
  key: string; title: string; pipeline: string; files: string[]; creates?: string[]; boundary: string; problem: string; change: string
  impact: string; rollback: string; evidence: SurveyEvidence[]; keep: string[]; depends: string[]; risk: SurveyLevel
  verify: { method: string; criterion: string }[]; together?: string
  tests: { add: string[]; imports?: string[]; remove: { test: string; reason: string }[]; contract: { test: string; old: string; new: string; why: string }[] }
  measure?: { metric: string; task: string; argv: string[]; repeat: number }
  hypothesis?: { claim: string; check: string }
  contract_change?: { impact: string; compatibility: string; migration: string; rollback: string }
}
/** A run record under `raw/refactor/runs/`: a survey, or a run of the earlier workflow (`kind` absent). */
export type Survey = {
  id: string; kind?: 'survey'; mode: RefactorMode | LegacyMode; state: string; phase: string; created: number
  generation?: number; recheck?: string | null; role?: { model: string; effort: string }; roles?: RefactorRoles | null
  stopped: { reason: string; detail: string } | null
  live?: { phase: string; since: number; tools: number; last: string } | null   // the running turn: `refactor.Worker.live`
  spent: { seconds: number; calls: number; tokens: number; unknown?: boolean }; base?: string; branch?: string
  baseline?: { cmd: string; ok: boolean; code: number | null; reason: string; failures: string[]; parsed: boolean }
  models?: { phase: string; requested: string; reported: string }[]
  map?: { pipelines: { id: string; name: string; entry: string; paths: string[]; role: string }[]
    shared: { path: string; used_by: string[] }[]; excluded: { path: string; reason: string }[]
    omm: { used: boolean; diverged: string[] }; unchecked: string[] }
  pipelines?: Record<string, SurveyPipeline>
  survey?: { coverage: { scope: string; unchecked: string[]; excluded: { path: string; reason: string }[] }; nothing?: string }
  specs?: string[]
  goal?: string; steps?: { n: number; state: string; spec: string | null; pr?: number }[]
}

/** A repository and how far the wiki is attached to it (`tool/main/connect.py`). */
export type Project = {
  id: string
  path: string
  state: '연결 완료' | '일부'
  missing: string[]
  notes: string[]
  probing: boolean
  survey?: SurveyProgress | null
  powershell?: Pick<PowerShellStatus, 'windows' | 'executable' | 'version' | 'major' | 'needs_install'>
}
export type PowerShellStatus = {
  windows: boolean; executable: string | null; version: string | null; major: number | null
  needs_install: boolean; winget: boolean; download: string
  install: { running: boolean; output: string; code: number | null }
}
export type SurveyProgress = {
  sid?: string
  state?: string
  turn?: number
  turns?: number
  label?: string
  tokens?: number
  limit?: number
  why?: string
  reason?: string
}
export type Choice = { id: string; label: string; note: string }
export type Options = {
  packaged?: boolean
  projects: Project[]
  models: (Choice & { efforts?: Choice[]; is_default?: boolean; supports_fast?: boolean })[]
  efforts: Choice[]
  codex_error: string
  /** The Codex model list is being fetched in the background (the list here may be an older one); read again. */
  codex_pending: boolean
  agy_pending?: boolean
  agy_error?: string
}

export type Turn = {
  attachments?: Attachment[]
  ts: number
  /** `result`: a spec's outcome told back into the `next` conversation. */
  role: 'user' | 'assistant' | 'result'
  text: string
  /** What the person said, when the CLI was sent more — the gathered
   *  materials, or the results in front of it. */
  said?: string
  propose?: boolean
  blocks?: Block[]
  spec?: string
  source?: string
  error?: string
  verification?: Verification
  simple_text?: string
  simple_error?: string
  simple_meta?: { ms?: number; cost_usd?: number }
  ms?: number
  cost_usd?: number
  model?: string
  session_id?: string
  tokens?: Tokens
  /** The `knowledge.Run` this turn belongs to (stage 9). */
  run_id?: string
  cancelled?: boolean
}

export type Tokens = {
  in?: number
  out?: number
  cache_read?: number
  cache_write?: number
  reasoning?: number
}

/** How an answer was checked before it was published (stage 7 of
 *  `docs/plans/jev/`): only what the server's `verified-answer/1` says, never
 *  guessed from the text. An answer without one was not checked. */
export type Verification = {
  status: 'complete' | 'partial' | 'abstained' | 'verification_unavailable' | 'unverified'
  verified: boolean
  degraded: boolean
  /** The host model, not Jev, settled part of it where Jev was not confident: never shown as verified. */
  host_checked?: boolean
  reason: string | null
  missing_requirements: { id: string; text: string }[]
  conflicts: { claim_id: string; evidence: string[] }[]
  citations: { cite: string }[]
}

export type Ev = {
  kind: 'hits' | 'delta' | 'tool' | 'done' | 'error' | 'blocks' | 'step' | 'cancelled'
    | 'simple_start' | 'simple_delta' | 'simple_done' | 'simple_error'
  text: string
  /** Every event of a run carries its run and its place in it. */
  run_id?: string
  seq?: number
  /** A `step`: where the run is — `retrieve`, `expand`, `verify`, `publish`… */
  stage?: string
  status?: string
  code?: string
  pages?: string[]
  blocks?: Block[]
  verification?: Verification
  ms?: number
  error?: boolean
  session_id?: string
  model?: string
  cost_usd?: number
  tokens?: Tokens
}

export type Kind = '교정' | '재입력' | '부분수행' | '되돌림'
export const KINDS: Kind[] = ['교정', '재입력', '부분수행', '되돌림']

export type ReviewSource = { repo: string; task: string; header: string }
export type OpenCitation = (path: string, line: number, review?: ReviewSource) => void

export function reviewSource(repo: string, task: string, original: string): ReviewSource {
  return { repo, task, header: original.trimStart().split('\n', 1)[0].slice(0, 200) }
}

export const reviewPeek = ({ repo, task, header }: ReviewSource, path: string, line: number) =>
  get(`/api/specs/${encodeURIComponent(task)}/review/file?${new URLSearchParams({ header, path, line: String(line) })}`, repo)
    .then((r) => json<Peek>(r, '리뷰 원본'))

export type Peek = {
  revision?: string
  path: string
  start: number
  line: number
  total: number
  lines: string[]
}

// This window's project, sent as `X-Project` with every request and kept in its own `sessionStorage`:
// a reload keeps it, and a new window takes the default its first channel list names. A repository
// gone from disk is refused (409) with `X-Project-Moved` naming the hub, and the screen follows.
// Blocked or full, the store only means a window that does not remember its project (review R1-1).
const keep = (name: string) => { try { sessionStorage.setItem('project', name) } catch { /* as above */ } }
let claimed = (() => { try { return sessionStorage.getItem('project') ?? '' } catch { return '' } })()
// Until a project is known, all but the channel list waits: a request would land in the server's default.
let known: () => void = () => {}
const claimedOnce = new Promise<void>((resolve) => (known = resolve))
if (claimed) known()

export const claim = (name: string) => {
  claimed = name
  keep(name)
  known()
}

export async function scoped(url: string, owner?: string): Promise<Record<string, string>> {
  // Standalone preferences owns machine settings and must not wait for a project selection.
  if (['settings', 'updates'].includes(new URLSearchParams(location.search).get('page') ?? '')) return {}
  if (!url.startsWith('/api/channels')) await claimedOnce
  const repo = owner ?? claimed
  return repo ? { 'X-Project': encodeURIComponent(repo) } : {}
}

/** The hub, when the server refused this screen's project as gone, for the one place that follows. */
function moved(res: Response) {
  const to = res.headers.get('X-Project-Moved')
  if (to) window.dispatchEvent(new CustomEvent('project-moved', { detail: decodeURIComponent(to) }))
}

export const get = async (url: string, owner?: string, signal?: AbortSignal) => fetch(url, { headers: await scoped(url, owner), signal })

function errorDetail(detail: unknown): string {
  if (typeof detail === 'string') return detail
  if (!Array.isArray(detail)) return ''
  return detail.flatMap((issue) => {
    if (typeof issue?.msg !== 'string') return []
    const field = Array.isArray(issue.loc)
      ? issue.loc.filter((v: unknown) => (typeof v === 'string' && v !== 'body') || typeof v === 'number').join('.')
      : ''
    return [field ? `${field} — ${issue.msg}` : issue.msg]
  }).join('\n')
}

export async function json<T>(res: Response, what: string): Promise<T> {
  if (!res.ok) {
    moved(res)
    let detail = ''
    try {
      detail = errorDetail((await res.json()).detail)
    } catch {
      // With a body that is not JSON, the status code is all there is to say.
    }
    throw new Error(detail || `${what} — 서버가 ${res.status} 로 답했다`)
  }
  return res.json()
}

export const post = async (url: string, body?: unknown, method = 'POST', owner?: string, options?: Pick<RequestInit, 'keepalive'>) =>
  fetch(url, {
    ...options,
    method,
    headers: { 'Content-Type': 'application/json', ...(await scoped(url, owner)) },
    body: body === undefined ? undefined : JSON.stringify(body),
  })

export const getChannels = () =>
  get('/api/channels').then((r) => json<Channel[]>(r, '채널 목록'))

export const getGraph = (repo: string) =>
  get(`/api/graph?${new URLSearchParams({ repo })}`).then((r) => json<MapData>(r, '지도'))

export const getOptions = (signal?: AbortSignal) =>
  get('/api/options', undefined, signal).then((r) => json<Options>(r, '고를 것'))

/** `getOptions`, read again every 3 s while the server fetches the Codex model list in the background
 *  (`codex_pending`); `onEach` takes every answer, so the pickers show what there is meanwhile. Once `signal`
 *  aborts, nothing more is read, reported or thrown. */
export async function watchOptions(onEach: (options: Options) => void, signal: AbortSignal): Promise<void> {
  while (!signal.aborted) {
    let options: Options
    try {
      options = await getOptions(signal)
    } catch (err) {
      if (signal.aborted) return
      throw err
    }
    if (signal.aborted) return
    onEach(options)
    if (!options.codex_pending && !options.agy_pending) return
    await new Promise((done) => window.setTimeout(done, 3000))
  }
}

export const getLog = (id: string, legacy = false) =>
  get(`/api/log/${id}?legacy=${legacy}`).then((r) => json<Turn[]>(r, '기록'))

/** What a clear does with the conversation: kept as a transcript and memory
 *  pair in the repository's `.wiki/memory/`, or deleted from the record. */
export type Keep = 'memory' | 'delete'
export type Kept = { ok: boolean; raw?: string; memory?: string; fault?: string }

export const reset = (id: string, keep: Keep) =>
  post(`/api/reset/${id}`, { keep }).then((r) => json<Kept>(r, '문맥 지우기'))

/** Every channel shares the project; conversations are kept per project and
 *  per channel. */
export const setConfig = (id: string, cfg: { repo: string; model?: string; effort?: string; refactor_mode?: RefactorMode }) =>
  post(`/api/config/${id}`, cfg).then((r) => json<{ kept: boolean; switched: boolean; repo: string }>(r, '설정'))

/** Name one category at the moment it went wrong, in the census's format. */
export const mark = (
  id: string,
  body: { kind: Kind; user_text: string; assistant_text: string; session_id?: string },
) => post(`/api/mark/${id}`, body).then((r) => json<{ ok: boolean; total: number }>(r, '표시'))

/** The place a cited `path:line` points at. */
export const peek = (repo: string, path: string, line: number) =>
  get(
    `/api/file?${new URLSearchParams({ repo, path, line: String(line), around: '25' })}`,
  ).then((r) => json<Peek>(r, '파일'))

/** Render what a screen is about to show. Failure returns the original.
 *
 *  It calls the phase-one translator directly. Identifiers, paths, links and
 *  config values are lifted out before the request, so there is nothing for
 *  this side to mask. */
export const render = (texts: string[], direction: 'en->ko' | 'ko->en' = 'en->ko') =>
  post('/api/translate', { texts, direction }).then((r) => json<{ texts: string[] }>(r, '번역'))

/** A verified answer's rendering. A translation that changed a number or an
 *  identifier comes back as the original, with a status saying so. */
export async function renderChecked(texts: string[]): Promise<{ texts: string[]; statuses: string[]; off: boolean }> {
  const parts = batches(texts)
  const done = await Promise.all(parts.map((part) =>
    post('/api/translate', { texts: part, direction: 'en->ko', checked: true }).then((r) =>
      json<{ texts: string[]; statuses?: string[]; off?: boolean }>(r, '번역'),
    )))
  return {
    texts: done.flatMap((d) => d.texts),
    statuses: done.flatMap((d, n) => d.statuses ?? parts[n].map(() => '')),
    off: done.some((d) => d.off),
  }
}

/** For more than one request holds. Order and count survive intact.
 *
 *  The splitting lives here alone. Split at each call site and changing the
 *  limit means editing as many places as there are screens. Both of
 *  `tool/main/app.py`'s limits: a verified answer of 45 paragraphs sent
 *  whole was refused (413) and stayed English whole. */
const BATCH = 40
const CHARS = 40_000

function batches(texts: string[]): string[][] {
  const out: string[][] = []
  let size = CHARS
  for (const text of texts) {
    if (size + text.length > CHARS || out[out.length - 1].length >= BATCH) {
      out.push([])
      size = 0
    }
    out[out.length - 1].push(text)
    size += text.length
  }
  return out
}

export async function renderAll(
  texts: string[],
  direction: 'en->ko' | 'ko->en' = 'en->ko',
): Promise<string[]> {
  const done = await Promise.all(batches(texts).map((part) => render(part, direction)))
  return done.flatMap((d) => d.texts)
}

/** Read a `text/event-stream` body and hand back each event in order.
 *
 *  It is SSE without `EventSource`, because `EventSource` is GET only and an
 *  utterance has to travel in the body. A reply that is not a stream becomes
 *  one error event carrying the server's reason. */
async function events<E>(res: Response, onEvent: (ev: E) => void, error: (text: string) => E): Promise<void> {
  if (!res.ok || !res.body) {
    moved(res)
    let detail = ''
    try {
      detail = errorDetail((await res.json()).detail)
    } catch {
      // The status code is all there is to say.
    }
    onEvent(error(detail || `서버가 ${res.status} 로 답했다`))
    return
  }
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    // In SSE a blank line ends one event. The last piece has not ended yet,
    // so it is carried over.
    const chunks = buffer.split('\n\n')
    buffer = chunks.pop() ?? ''
    for (const chunk of chunks) {
      const line = chunk.split('\n').find((l) => l.startsWith('data: '))
      if (!line) continue
      try {
        onEvent(JSON.parse(line.slice(6)))
      } catch {
        // Half a JSON object is dropped. The next event is coming.
      }
    }
  }
}

/** Who a hub document is written for (`search.sources.AUDIENCES`). */
export type Audience = 'product' | 'hooks' | 'jev'

/** Ask the wiki under one focus and hand back the events in order.
 *  `propose`: the server gathers the materials for candidates (`next` only).
 *  `audiences`: narrow retrieval to those documents; null searches every audience. */
export type Intake = 'problem' | 'feature'

export async function say(id: string, text: string, onEvent: (ev: Ev) => void, propose = false,
  audiences: Audience[] | null = null, kind: Intake | null = null): Promise<void> {
  await events(await post(`/api/say/${id}`, { text, propose, audiences, ...(kind ? { kind } : {}) }), onEvent,
    (t): Ev => ({ kind: 'error', text: t }))
}

// -- Jev and a question's run (stage 9 of `docs/plans/jev/`) -----------------

export type JevMode = 'off' | 'shadow' | 'active'
export type JevLimits = { seconds: number; calls: number; candidates: number }
/** The Jev settings as the server reads them now. `key` is only whether one exists. */
export type Jev = {
  mode: JevMode
  mode_source: 'app' | 'file' | 'environment' | 'legacy' | 'default'
  model: string
  key: boolean; key_source: string
  health: 'disabled' | 'configured' | 'unavailable'
  problem: string | null
  file: string
  disabled_sources: string[]
  limits: JevLimits
  /** Checkouts active mode is limited to; empty: every checkout. */
  active_projects: string[]
  /** Active where the mode came from, shadow here: this checkout is not among `active_projects`. */
  canary: boolean
  file_mode: JevMode   // without the app's saved mode; saving this one clears that
}
export type Probe = { health: 'reachable' | 'auth_failed' | 'unavailable'; category: string; expected: boolean | null;
  elapsed_ms?: number | null }
export type KnowledgeStatus = {
  jev: Jev
  families: string[]
  sources: { held: string[]; searched: string[] }
  generation: unknown
  runs: { run_id: string; focus: string; stage: string; seq: number }[]
}

export type PathStep = { node: string; node_kind: string; edge_id?: string; kind?: string; reverse?: boolean
  origin?: string; confidence?: number }
export type GraphPath = { lane: string; seed: string; to: string; hops: number; status: string; steps: PathStep[] }
export type Support = 'supported' | 'unverified' | 'conflict' | 'untrusted' | 'not_cited'
export type RunEvidence = {
  chunk_id: string
  kind: string
  revision: string
  locator: { path?: string; line?: number; start_line?: number } & Record<string, unknown>
  language?: string
  text_en?: string
  lane?: string
  relevance?: number | null
  cite: string
  support: Support
  /** The file now: still the revision the run read, or no longer — then only
   *  the run's snapshot of it remains. `null` for evidence that is not a file. */
  now?: 'same' | 'changed' | 'missing' | 'unreadable' | null
}
/** `run-summary/1`: what one question found and published, and why it ended so. */
export type RunSummary = {
  run_id: string
  done: boolean
  focus: string
  outcome: string
  reason: string | null
  settings?: Jev
  repository_state?: { observed_at?: string; text?: string } | null
  retrieval?: { status: string; reason: string | null; fallback: boolean; sources: string[] | null } | null
  evidence?: RunEvidence[]
  graph?: {
    seeds: string[]
    paths: GraphPath[]
    bridges: string[]
    discarded: number
    nodes: Record<string, { kind: string; label: string; type: string }>
    edges: Record<string, { kind: string; directed: boolean; origin: string; confidence: number
      spans: { locator?: { path?: string; start_line?: number }; quote?: string | null }[] }>
    detail?: string
  }
  claims?: { claim_id: string; kind: string; state: string; reason: string | null }[]
  notes?: { code: string; reason?: string; [k: string]: unknown }[]
}

export type JevSettings = Jev & { models: string[] }
export const getJev = () => get('/api/jev').then((r) => json<JevSettings>(r, '분류 모델 설정'))
export const probeJev = () => post('/api/jev/probe').then((r) => json<Probe>(r, '분류 모델 연결 시험'))
export const setJev = (body: { model?: string; mode: JevMode | null; disabled_sources: string[]; limits: JevLimits }) =>
  post('/api/jev/settings', body).then((r) => json<JevSettings>(r, '분류 모델 설정'))
export const getKnowledge = () => get('/api/knowledge/status').then((r) => json<KnowledgeStatus>(r, '질문 상태'))
export const getRun = (id: string) => get(`/api/knowledge/runs/${id}`).then((r) => json<RunSummary>(r, '실행'))
export const cancelRun = (id: string) =>
  post(`/api/knowledge/runs/${id}/cancel`).then((r) => json<{ ok: boolean; done: boolean }>(r, '멈춤'))
/** Reattach to a run after the last `seq` seen: its rest, tailed while it runs. */
export async function runEvents(id: string, after: number, onEvent: (ev: Ev) => void): Promise<void> {
  await events(await get(`/api/knowledge/runs/${id}/events?after=${after}`), onEvent,
    (t): Ev => ({ kind: 'error', text: t }))
}

// -- Task specs ---------------------------------------------------------------

/** A named block the `next` focus ends an answer with, as the server checked
 *  it. A `spec` block arrives as the id of the card it made, one per spec. */
export type ChoiceQuestion = { header?: string; question: string; options: { label: string; note?: string; preview?: string }[]; multi?: boolean }
export type Block =
  | { name: 'candidates'; value: { title: string; why?: string; source?: string }[]; error?: undefined }
  | { name: 'choices'; value: ChoiceQuestion | { questions: ChoiceQuestion[] };
      error?: undefined }
  | { name: 'spec'; id: string; error?: undefined }
  | { name: string; error: string }

/** One review round as the loop recorded it. A `stale` one read a head or
 *  base that moved before it ended, and is not counted. */
export type Round = {
  n: number
  head: string
  base: string
  findings: { P0: number; P1: number; P2: number }
  verdict: 'allow' | 'deny'
  stale?: boolean
  gate?: { ok: boolean | null; cmd: string | null; head: string | null }
  disposition?: { finding: string; id?: string | null; action: string; evidence?: string }[] | null
  /** The criteria this round was judged by — a plan reaching past its root is `mixed`. Absent before PR 6. */
  profile?: ReviewProfile
  profile_version?: number
  /** `limited`: findings without a `finding-meta` block, so without ids. */
  identity?: 'full' | 'limited'
  /** The review cell that gave this verdict, as it ran then. */
  reviewer?: { model: string | null; effort: string | null; session_id: string | null; cell: string; tools: string; mode?: 'read-only' | 'cloud-verification' }
  /** The findings with the server's ids; absent on a stale round and before PR 6. */
  items?: { id: string | null; grade: string; head: string; component?: string; possible?: string | null;
    disposition?: string | null }[]
}

export type ReviewProfile = 'plan' | 'code' | 'mixed'

/** What the server ran on a head. `round` is the checks a change maps to,
 *  run every round; `final` is the full gate, once, on the head a review
 *  allowed. Only a passing `final` on the approved head lets `[머지]` through. */
export type Validation = {
  version: number
  round: {
    head: string; base_oid: string; commands: string[]; selection: 'mapped' | 'full' | 'deferred'; ok: boolean; finished_at: number
  } | null
  final: {
    head: string; base_oid: string; command: string; environment_digest: string; ok: boolean; code: number | null
    reason: string; finished_at: number | null
    pending?: boolean
    backend?: 'ci' | 'local'
    elapsed_seconds?: number
    verification?: {
      backend: 'ci' | 'local'; url?: string; run_id?: number; attempt?: number; workflow?: string
      status?: string; conclusion?: string
      jobs?: { name: string; status: string; conclusion?: string }[]
    }
  } | null
  phase: 'final_running' | null
}

/** How a person reads a review profile. */
export const PROFILE_LABEL: Record<ReviewProfile, string> = { plan: '계획', code: '코드', mixed: '계획+코드' }

export type ResearchLimits = { seconds: number; calls: number; tokens: number }
export type ResearchModel = { model: string; effort: string }
export type Recovery = {
  issue_id: string
  /** required · limits · researching · fixing · fixed · exhausted · ruled, or why research stopped. */
  phase: string
  trigger: { issue: string; kind: 'recurrence' | 'repeat' | 'oscillation' | 'backstop'; rounds: number[]; evidence?: string[] } | null
  cycles_started: number
  limits: ResearchLimits | null
  spent: { seconds: number; calls: number; tokens: number; unknown: boolean; accepted?: boolean }
  active: { cycle: number; round: number; status: string; page?: string; researcher?: ResearchModel; researcher_source?: string } | null
  /** `fixed`, or `abandoned` when a later round started a new cycle before its fix went out. */
  attempts: { cycle: number; round: number; status: 'fixed' | 'abandoned'; page?: string; hypothesis?: string;
    outcome: { round: number; result: 'repeated' | 'cleared' } | null }[]
}

export type TaskIdentity = { repo: string; id: string; born?: number }

export type Spec = TaskIdentity & {
  attachments?: Attachment[]
  cleanup_complete?: boolean
  /** The work model its turns last ran on. */
  cell?: { model: string; effort: string; fast?: boolean }
  research_model?: ResearchModel | null
  rev: number
  workspace_mode?: 'branch'
  branch?: string
  revisions?: { rev: number; reason: string; goal: string; out: string[]; done: string[] }[]
  goal: string
  out: string[]
  done: string[]
  grounds: { pages: string[]; files: string[]; rules: string[] }
  decisions: { what: string; why: string; rejected: string }[]
  /** The review criteria the spec asked for; the server reads an old spec as `code`. */
  review_profile: ReviewProfile
  review_profile_version: number
  artifact_root: string | null
  source: { focus: string; turn: number; plan: { path: string; row: string } | null; refactor_generation?: number
    /** The maintenance entrance it came through (`[문제 고치기]` or `[기능 추가]`). */
    kind?: Intake }
  state: string
  /** Why a `멈춤` stopped: one of the stage 4 plan's table. */
  stopped: { reason: string; detail: string; retry_at?: number | null } | null
  /** Research owed before another fix of a recurring finding, by issue id (reliability PR 8). */
  recovery?: Record<string, Recovery>
  worktree: string | null
  pr: { number: number; url: string; base?: string; head?: string; branch?: string } | null
  report: { item: string; pass: boolean; evidence?: string }[] | null
  gate: { ok: boolean; reason: string; cmd: string; tail: string } | null
  fault: string | null
  /** A plan row's commit still owed after the PR went up: no round before it. */
  plan_commit?: 'asked' | 'pushed' | null
  missing: string[]
  rounds?: Round[]
  /** The head the last counted round allowed: what `[머지]` is bound to. */
  approved?: string | null
  merge_request?: { head: string; base: string; rev: number; pr: number; skip_ci?: boolean } | null
  validation?: Validation
  /** The gate running for this task now (`since` in epoch seconds); the server holds it only while it runs.
   *  `eta`: the whole run in seconds — median and 80% range — or `over` past every earlier run (`gate_eta`). */
  gating?: {
    kind: 'round' | 'final'; since: number
    eta?: { total: number; low: number; high: number } | { over: true } | null
  } | null
  /** In `머지 가능`, why the final gate does not stand for `approved` now —
   *  the server's `specs.proven`, never judged here. Empty only when `[머지]`
   *  may go; `null` in every other state. */
  unproven?: string | null
  /** The work cell waits on a person's approval. Not a state. */
  waiting?: boolean
  p2?: string[]
  p2_comment?: string
  extra?: number
  merge?: { commit: string; base: string } | null
  merge_progress?: { stage: string; state: 'running' | 'waiting_review' | 'queued' | 'blocked' | 'completed';
    started_at: number; updated_at: number; steps: { text: string; ts: number }[] } | null
  cleanup?: string[]
  /** Who holds a `머지 대기`: "대기열" or "자동 머지 — 검사 대기". */
  queued?: string | null
  implementation_environment?: 'local' | 'claude-cloud' | 'external'
  reviewer?: { model: string; effort: string }; oneshot?: { models?: object }   // a oneshot's fixed models hold `cell` and `reviewer`
  local_verification?: LocalVerification
  /** A plan the Plan action drafts: its phase, budget and hand-off (reliability PR 7). */
  planning?: Planning | null
  /** A survey spec's block (`survey` set), or a card of the earlier workflow (`run`, a legacy `mode`). */
  refactor?: { mode?: RefactorMode | LegacyMode; files?: string[]; run?: string; survey?: string; base?: string
    pipeline?: string; evidence?: string[]; depends?: string[]; detail?: SurveySpec; roles?: RefactorRoles
    /** Jev's mode where a fitted `refactor.mode` disagreed and the spec held under it too; the card runs in `mode`. */
    jev_mode?: RefactorMode }
  /** What `refactor_run` checked before the pull request (`docs/plans/refactor/7-purpose-modes.md`, Execution). */
  refactor_check?: { changed?: string[]; final?: 'ci' | 'local'; ok?: boolean; unparsed?: boolean
    baseline?: { cmd: string; code: number | null; failures: string[] }; new?: string[]; pre_existing?: string[]
    measured?: { metric: string; task: string; argv: string[]; repeat: number; before: { median_ms: number }; after: { median_ms: number } } }
  refactor_frozen?: { tests: string[]; head: string }
}

export type LinkPair = { id: string; source: string; target: string; reason: string }
export const orphanLinks = (repo: string) => get('/api/graph/orphan-links', repo)
  .then(r => json<{repo: string; pairs: LinkPair[]}>(r, '고아 문서 연결'))
export const approveLinks = (repo: string, ids: string[]) => post('/api/specs/orphan-links', { ids }, 'POST', repo)
  .then(r => json<{id: string}>(r, '연결 명세 만들기'))

export const getSpecs = (owner?: string) =>
  get('/api/specs', owner).then((r) => json<{ project: string; gate: string; specs: Spec[]; worker?: Spec['cell'] | null }>(r, '명세'))
export const saveSpec = (id: string, body: { rev: number; goal: string; out: string[]; done: string[]; slug: string; reason?: string }) =>
  post(`/api/specs/${id}`, body, 'PUT').then((r) => json<Spec>(r, '명세 저장'))
export const startSpec = (id: string, choice: { model: string; effort: string; fast?: boolean }) =>
  post(`/api/specs/${id}/start`, choice).then((r) => json<{ path: string; turn: string }>(r, '시작'))
export const dropSpec = (id: string) => post(`/api/specs/${id}/drop`).then((r) => json(r, '버리기'))
export const checkoutSpec = (id: string) => post(`/api/specs/${id}/checkout`).then((r) => json<{ path: string }>(r, '브랜치 열기'))

// -- The Plan action -----------------------------------------------------------

export type PlanRole = { model: string; effort: string }
export type RefactorRoles = { survey: PlanRole; worker: PlanRole; reviewer: PlanRole }   // fixed at `[리팩터링 시작]`
export type PlanLimits = { seconds: number; calls: number; tokens: number }
export type PlanPhase = 'collect' | 'clarify' | 'research' | 'outline' | 'stages' | 'validate' | 'publish'
  | 'handoff' | 'stopped'
export type Planning = {
  version: number
  phase: PlanPhase
  artifact_root: string
  roles: { planner: PlanRole; reviser: PlanRole; reviewer: PlanRole }
  limits: PlanLimits | null
  /** `calls` counts turns sent to the planner; `unknown`: a turn came back without usage, so the spend is a lower bound. */
  spent: PlanLimits & { tools: number; unknown: boolean }
  /** Usage reported after an answer crossed the token ceiling: a failed ceiling check. */
  overrun?: { tokens: number; limit: number } | null
  questions: { id: string; question: string; options: { label: string; note: string }[] }[]
  questions_rev: number
  answers: { id: string; question: string; choice: string }[] | null
  source_manifest: { id: string; title: string; url: string; kind: 'web' | 'local' }[] | null
  artifact_manifest: { path: string }[] | null
  publication: { head: string | null; pr: { number: number; url: string } | null }
  stopped: { reason: string; detail: string; phase: PlanPhase } | null
}

export const PLAN_PHASE: Record<PlanPhase, string> = {
  collect: '자료 모으는 중', clarify: '답 기다림', research: '조사 중', outline: '개요 쓰는 중', stages: '단계 쓰는 중',
  validate: '검사 중', publish: '올리는 중', handoff: '리뷰로 넘김', stopped: '멈춤',
}
export const PLAN_STOP: Record<string, string> = {
  cancelled: '취소', restart: '서버 재시작', deadline: '시간 한도', calls: '호출 한도', tokens: '토큰 한도',
  budget_unknown: '사용량을 모름', web_unavailable: '웹 조사 미완료', format: '답 형식', invalid: '검사 실패',
  root_exists: '폴더가 이미 있음', worktree_moved: '작업트리가 움직임', publish_failed: '올리기 실패',
  host: '호스트 오류', broken: '내부 오류',
}

export type PlanRequest = {
  /** Made once per form: a second press of the same form is the same plan. */
  request_id: string
  goal: string
  context: string
  slug: string
  stages: number | null
  roles: { planner: PlanRole; reviser: PlanRole; reviewer: PlanRole }
  limits: PlanLimits
}

export const startPlan = (body: PlanRequest, owner: string) => post('/api/plans', body, 'POST', owner).then((r) => json<Spec>(r, '계획'))
export const answerPlan = (id: string, revision: number, answers: { id: string; choice: string }[]) =>
  post(`/api/plans/${id}/answers`, { revision, answers }).then((r) => json<Spec>(r, '답'))
export const resumePlan = (id: string) => post(`/api/plans/${id}/resume`).then((r) => json<Spec>(r, '재개'))
export const cancelPlan = (id: string) => post(`/api/plans/${id}/cancel`).then((r) => json<Spec>(r, '취소'))

// -- The review loop -----------------------------------------------------------

export type Pr = {
  number: number
  title: string
  branch: string
  head: string
  url: string
  fork: boolean
  spec: string | null
  state: string | null
  /** Why it cannot go into a loop from the list; empty when it can. */
  why: string
  pickable: boolean
}

/** A spec's place in the loop, whichever project it is in. */
export type LoopRow = TaskIdentity & {
  state: string
  stopped: { reason: string; detail: string } | null
  pr: number | null
  round: number
  worktree: string | null
  waiting: boolean
  queued?: string | null
  cell?: { model: string; effort: string; fast?: boolean } | null
}

/** `review_models`: a repository's own reviewer, by its name. `repo`, sent only: the repository a pick is saved for. */
export type LoopSettings = { rounds: number; concurrent: number; review_model: string; review_effort: string; auto_merge?: boolean
  review_models?: Record<string, { model: string; effort: string }>; repo?: string
  research_models?: Record<string, ResearchModel | null>; research_model?: ResearchModel }

export const getPrs = () =>
  get('/api/prs').then((r) => json<{ project: string; rows: Pr[]; error?: string }>(r, 'PR 목록'))
export const startLoops = (prs: number[], implementation_environment: 'local' | 'claude-cloud' | 'external' = 'local', owner?: string,
  cell?: { model: string; effort: string; fast?: boolean }) =>
  post('/api/loops', { prs, implementation_environment, cell }, 'POST', owner).then((r) =>
    json<{ results: { number: number; id?: string; error?: string }[] }>(r, '리뷰 루프'))
export const getLoops = () =>
  get('/api/loops').then((r) => json<{ loops: LoopRow[]; turns: TurnRow[]; answers: number }>(r, '루프'))
/** A running turn in any project; `spec` is the task that owns its worktree, if one does. */
/** `cell`: the model the turn runs on. */
export type TurnRow = { path: string; repo: string; spec: TaskIdentity | null; turn?: string; cell?: { model: string; effort: string; fast?: boolean } }
export const mergeSpec = (id: string, head: string, owner?: string, options?: { skipCi?: boolean }) =>
  post(`/api/specs/${id}/merge`, options?.skipCi ? { head, skip_ci: true } : { head }, 'POST', owner)
    .then((r) => json<Spec>(r, '머지'))
export const settleSpec = (id: string, choice: 'accept' | 'reopen', owner?: string) =>
  post(`/api/specs/${id}/settle`, { choice }, 'POST', owner).then((r) => json<Spec>(r, '끝내기'))
export const resumeSpec = (spec: Spec, note = '', limits?: ResearchLimits, cell?: Spec['cell'], research_model?: ResearchModel) =>
  post(`/api/specs/${spec.id}/resume`, { born: spec.born, note, limits, cell, research_model }, 'POST', spec.repo)
    .then((r) => json<Spec>(r, '계속'))
export const haltSpec = (id: string, owner?: string) => post(`/api/specs/${id}/halt`, undefined, 'POST', owner).then((r) => json<Spec>(r, '멈춤'))
type Selection = { model: string; effort: string; locked: boolean; effort_locked?: boolean; source: string; error: string }
export type ReviewSetup = { identity: string; repo: string; born?: number; pr: number; head?: string; reviewer: Selection; research: Selection }
export const reviewSetup = (id: string, owner: string) =>
  get(`/api/specs/${id}/review/setup`, owner).then(r => json<ReviewSetup>(r, '리뷰 설정'))
export const reviewSpec = (id: string, owner: string, expected_setup?: string) => post(`/api/specs/${id}/review`, expected_setup === undefined ? undefined : { expected_setup }, 'POST', owner).then((r) => json<Spec>(r, '다음 리뷰 라운드'))
export const cloudInstructions = (id: string, owner: string) => get(`/api/specs/${id}/cloud-instructions`, owner).then((r) => json<{ text: string }>(r, '클라우드 인계'))
export const reviewLog = (id: string, owner: string) => get(`/api/specs/${id}/review/log`, owner).then((r) =>
  json<{ rows: WorkTurn[]; running: Running | null }>(r, '리뷰 기록'))
export async function reviewEvents(id: string, owner: string, turn: string, after: number,
  signal: AbortSignal, onEvent: (ev: WorkEv) => void): Promise<'gone' | void> {
  const url = `/api/specs/${id}/review/events?${new URLSearchParams({ turn, after: String(after) })}`
  const res = await fetch(url, { headers: await scoped(url, owner), signal })
  if (res.status === 410) return 'gone'
  await events(res, onEvent, workError)
}
export const roundFile = (id: string, n: number, what: 'order' | 'result', owner?: string) =>
  get(`/api/specs/${id}/rounds/${n}?what=${what}`, owner).then((r) => json<{ path: string; text: string }>(r, '라운드 파일'))
export const getLoopSettings = () => get('/api/loop/settings').then((r) => json<LoopSettings>(r, '루프 설정'))
export const setLoopSettings = (body: LoopSettings) =>
  post('/api/loop/settings', body, 'POST', body.repo).then((r) => json<LoopSettings>(r, '루프 설정'))

export type LocalVerification = {
  version: number
  state: 'waiting_environment' | 'waiting_review' | 'running' | 'runtime_passed' | 'verified'
    | 'waiting_cloud' | 'reanalysis' | 'unstable' | 'interrupted' | 'failed'
  head: string
  reason: string
  document_only?: boolean
  needs_research?: boolean
  flows?: { id: string; title: string; kind: string; ok: boolean; reason: string; command: string;
    executed_head: string; reuse_reason: string; log?: string; evidence: unknown; finished_at: number | null; attempts?: unknown[] }[]
  failures?: Record<string, string[]>
  published?: { head: string; state: string; id: number | null } | null
}

export type VerificationConfig = {
  repo: string
  settings: Record<string, unknown>
  manifest: { version: number; contracts: string[]; flows: { id: string; title: string; command: string; kind: string;
    environments: string[]; native?: unknown }[] } | null
  manifest_digest: string
  problem: string
}

export const getVerificationConfig = (repo: string, sid: string) =>
  get(`/api/verification/config?sid=${encodeURIComponent(sid)}`, repo).then((r) => json<VerificationConfig>(r, '로컬 검증 설정'))
export const saveVerificationConfig = (repo: string, sid: string, body: unknown) =>
  post(`/api/verification/config?sid=${encodeURIComponent(sid)}`, body, 'PUT', repo)
    .then((r) => json<VerificationConfig>(r, '로컬 검증 설정 저장'))
export const configureVerificationProtection = (repo: string, base: string) =>
  post('/api/verification/protection', { base }, 'POST', repo).then((r) => json(r, 'GitHub 필수 검사 설정'))

// -- Connecting a repository --------------------------------------------------

export type SurveySettings = {
  survey: boolean; survey_tokens: number; survey_minutes: number; survey_model: string; survey_effort: string
}
export type HubPlan = {
  needed: boolean
  refused: string
  lines: { file: string; change: string }[]
  links: { link: string; from: string; to: string | null }[]
  trust: boolean
  /** The Codex homes the trust is written to: the very list the digest covers. */
  homes?: string[]
  /** The interpreter every hook command names; the digest covers it with each file's whole new content. */
  python?: string
  digest: string
}
export type Estimate = {
  files: number
  code: number
  docs: number
  commits: number
  prs: number
  modules: number
  turns: number
  tokens: number
  seconds: number
  limit: { tokens: number; seconds: number }
  over: boolean
}
export type ConnectPlan = { hub: HubPlan; agents: string[]; adapter: Record<string, string> | null; unwire: string[]; survey: Estimate | null }

/** Whether this machine's hooks and skill links point at this hub yet. */
export type Hub = { name: string; needed: boolean; refused: string; checking: boolean; branch: string }
/** What [모두 다시 연결] writes: the hub move, then each connected repository's old hooks out, under one digest (`wiring.py`). */
export type RewirePlan = { refused: string; hub: HubPlan; digest: string; repos: { name: string; path: string; unwire: string[]; refused: string }[] }
export const rewirePlan = () => get('/api/rewire/plan').then((r) => json<RewirePlan>(r, '다시 연결 계획'))
export const rewire = (plan: string) => post('/api/rewire', { plan }).then((r) => json<{ ok: boolean; written: string[]; failed: string[] }>(r, '모두 다시 연결'))

export const getConnect = () =>
  get('/api/connect').then((r) => json<{ rows: Project[]; settings: SurveySettings; hub: Hub; powershell?: PowerShellStatus }>(r, '프로젝트 목록'))
export const installPowerShell = () =>
  post('/api/shell/install', {}).then((r) => json<{ ok?: boolean; download?: string; reason?: string }>(r, 'PowerShell 설치'))
export const connectPlan = (name: string) =>
  get(`/api/connect/${encodeURIComponent(name)}/plan`).then((r) => json<ConnectPlan>(r, '연결 계획'))
export const connect = (name: string, body: { hub: string; survey: boolean }) =>
  post(`/api/connect/${encodeURIComponent(name)}`, body, 'POST', name).then((r) => json<{ ok: boolean }>(r, '연결'))
/** [폴더 찾기]: the OS dialog's path, '' when closed, null where no dialog opens (501). */
export const browseFolder = () => post('/api/folders/browse').then((r) => (r.status === 501 ? null : json<{ path: string }>(r, '폴더 찾기').then((d) => d.path)))
export const addFolder = (path: string) => post('/api/folders', { path }).then((r) => json<{ name: string }>(r, '폴더 추가'))
export const reprobe = (name: string) =>
  post(`/api/connect/${encodeURIComponent(name)}/probe`).then((r) => json<{ ok: boolean }>(r, '다시 시험'))
export const setSurveySettings = (body: SurveySettings) =>
  post('/api/connect/settings', body).then((r) => json<SurveySettings>(r, '조사 설정'))

/** The model `[구조 문서 새로 고침]` runs on at a merge; an empty one skips the refresh. */
export type StructureSettings = { omm_model: string; omm_effort: string }
export const getStructureSettings = () =>
  get('/api/architecture/settings').then((r) => json<StructureSettings>(r, '구조 문서 새로 고침 설정'))
export const setStructureSettings = (body: StructureSettings) =>
  post('/api/architecture/settings', body).then((r) => json<StructureSettings>(r, '구조 문서 새로 고침 설정'))

/** The limits a review research cycle starts with (`recovery.SETTINGS`). */
export type ResearchSettings = { research_seconds: number; research_calls: number; research_tokens: number }
export const getResearchSettings = () =>
  get('/api/recovery/settings').then((r) => json<ResearchSettings>(r, '반복 발견 리서치 한도'))
export const setResearchSettings = (body: ResearchSettings) =>
  post('/api/recovery/settings', body).then((r) => json<ResearchSettings>(r, '반복 발견 리서치 한도'))
export type NetSettings = { download_mbps: number }
export const getNetSettings = () => get('/api/net/settings').then((r) => json<NetSettings>(r, '내려받기 속도 상한'))
export const setNetSettings = (body: NetSettings) =>
  post('/api/net/settings', body).then((r) => json<NetSettings>(r, '내려받기 속도 상한'))
/** Whether the server's own measurement launches the product muted (plan 18); heard by default. */
export type AstraSettings = {
  enabled: boolean
  mode: 'wait' | 'fallback'
  fallback_model: string
  fallback_effort: string
  max_codex_concurrent: number
}
export type AstraStatus = {
  status: 'unchecked' | 'healthy' | 'degraded_luna' | 'degraded_unverified'
  reason: string
  checked_at: number
  expires_at: number
  next_probe_at: number
  probe_in_flight: boolean
}
export const getAstraSettings = () => get('/api/astra-guard/settings').then((r) => json<AstraSettings>(r, 'Astra 보호'))
export const setAstraSettings = (body: AstraSettings) =>
  post('/api/astra-guard/settings', body).then((r) => json<AstraSettings>(r, 'Astra 보호'))
export const getAstraStatus = () => get('/api/astra-guard/status').then((r) => json<AstraStatus>(r, 'Astra 상태'))
export const probeAstra = () => post('/api/astra-guard/probe').then((r) => json<AstraStatus>(r, 'Astra 검사'))

export type MeasureSettings = { muted: boolean }
export const getMeasureSettings = () => get('/api/measure/settings').then((r) => json<MeasureSettings>(r, '실측 소리'))
export const setMeasureSettings = (body: MeasureSettings) =>
  post('/api/measure/settings', body).then((r) => json<MeasureSettings>(r, '실측 소리'))

/** What the server changed on its own: a spec moved, it started a turn, or a
 *  repository's connection changed. */
export type FeedEv =
  | { kind: 'notice'; seq: number; ts: number; title: string; body: string }
  | ({ kind: 'spec'; seq: number } & LoopRow)
  | { kind: 'turn'; seq: number; path: string; turn: string; session_id: string }
  | { kind: 'connect'; seq: number; repo: string }
  | { kind: 'review'; seq: number; repo: string; id: string; turn: string }
  | { kind: 'conversation'; seq: number; cid: string }
  | { kind: 'work-record'; seq: number; path: string }
  | { kind: 'work-state'; seq: number; path: string }
  | { kind: 'sync'; seq: number }

/** Tail the server's own changes until `signal` aborts or the stream drops. */
export async function loopEvents(onEvent: (ev: FeedEv) => void, signal: AbortSignal,
  after: number | undefined, ready: (cursor?: number, generation?: string) => void, generation?: string): Promise<void> {
  const params = new URLSearchParams()
  if (after !== undefined) params.set('after', String(after))
  if (generation !== undefined) params.set('generation', generation)
  const url = '/api/loops/events' + (params.size ? `?${params}` : '')
  const res = await fetch(url, { headers: await scoped(url), signal })
  if (res.ok) {
    const cursor = res.headers.get('X-Feed-Cursor')
    ready(cursor === null ? undefined : Number(cursor), res.headers.get('X-Feed-Generation') ?? undefined)
  }
  await events<FeedEv | null>(res, (ev) => ev && onEvent(ev), () => null)
}

// -- The translation switch ---------------------------------------------------

export type Usage = { month: string; usd: number | null; limit: number | null }
export type TranslationMode = 'off' | 'full' | 'partial'
export type Switch = { translate: boolean; mode?: TranslationMode; usage: Usage }

export const getSwitch = () => get('/api/switch').then((r) => json<Switch>(r, '번역 스위치'))
/** Set, `switch` tells every record on the page (the oneshot window's too); `modeOf` reads an older server's too. */
export const setSwitch = (mode: TranslationMode) => post('/api/switch', { mode }).then((r) => json<Switch>(r, '번역 스위치'))
  .then((s) => (window.dispatchEvent(new CustomEvent('switch', { detail: s })), s))
export const modeOf = (s?: Switch | null): TranslationMode => s?.mode ?? (s?.translate ? 'full' : 'off')

export const startMobile = () => post('/api/mobile/start').then((r) => json<import('./mobile').MobileStatus>(r, '휴대폰 연결'))
export const mobileLink = () => post('/api/mobile/link').then((r) => json<{ link: string; seconds: number }>(r, '휴대폰 연결 링크'))
export const stopMobile = () => post('/api/mobile/stop').then((r) => json<import('./mobile').MobileStatus>(r, '휴대폰 연결 해제'))

// -- Worktrees and their agents ----------------------------------------------

export type Worktree = {
  path: string
  name: string
  branch: string
  primary?: boolean
  dirty: boolean
  merged: boolean
  live: boolean
  busy: boolean
  /** A re-freeze has it on the old code; `branch` is the one it returns to. */
  refreezing?: boolean
}

export const getWorktrees = () =>
  get('/api/worktrees').then((r) => json<{ project: string; repo: string; rows: Worktree[] }>(r, '작업트리'))

export type ChangedFile = { path: string; added: number | null; deleted: number | null; binary: boolean; untracked: boolean }
export type Changes = { diff: string; base: string; truncated: boolean; omitted: string[]; files: ChangedFile[];
  totals: { files: number; added: number; deleted: number; binary: number; unknown: number } }
export const workDiff = (path: string, file = '') => get(`/api/work/diff?${new URLSearchParams({ path, file, preview: String(!!file) })}`)
  .then((r) => json<Changes>(r, '코드 변경 현황'))

export type ProviderStatus = {
  provider: 'claude' | 'codex' | 'deepseek' | 'agy'
  live: boolean; connection_ms: number | null; error: string
  quota: { name: string; used_percent: number | null; window_minutes?: number; resets_at: number | null; status?: string }[]
  usage: { input_tokens?: number; output_tokens?: number; cost_usd?: number; scope?: 'turn' | 'thread' }
}
export const providerUsage = (provider: 'claude' | 'codex' | 'agy', path = '') =>
  get(`/api/providers/${provider}/usage?${new URLSearchParams({ path })}`).then((r) => json<ProviderStatus>(r, '사용량'))
export const allProviderUsage = () => get('/api/providers/usage')
  .then((r) => json<{ providers: ProviderStatus[] }>(r, 'CLI 사용 한도'))
export const deleteTask = (id: string) => post(`/api/specs/${encodeURIComponent(id)}/delete`)
  .then((r) => json(r, '작업 삭제'))
/** `force`: stop what runs there and drop uncommitted changes — a person's delete. */
export const removeWorktree = (path: string, force = false) =>
  post('/api/worktrees/remove', { path, force }).then((r) => json<{ text: string }>(r, '작업트리 정리'))

/** Who answered an approval: a person, a session rule, or the server itself
 *  refusing a write outside the worktree or anything a read session asks. */
export type AnsweredBy = 'person' | 'session' | 'outside' | 'read' | 'timeout' | 'verification'

/** One event of a worktree's agent. `session_id` is the program's own id for
 *  the session, fixed for its life — what tells a late event from a current
 *  one, and what an approval answer has to name. `turn` and `seq` place it in
 *  the server's buffer of that turn, which a reattaching screen reads from. */
export type WorkEv = {
  kind: 'delta' | 'progress' | 'tool' | 'said' | 'hook' | 'compaction' | 'approval' | 'answered' | 'done' | 'error'
  text: string
  meta: {
    phase?: 'started' | 'completed'
    pre_tokens?: number
    /** A hook's: which event, and what it put into context. */
    event?: string
    context?: string
    /** A question's answers, one per question. */
    answers?: string[]
    id?: string
    tool?: string; item_id?: string; diff?: string   // which command streamed output is from; a file edit's `-`/`+` lines
    input?: Record<string, unknown>
    answer?: 'allow' | 'deny'
    allow?: boolean
    by?: AnsweredBy
    session?: boolean
    ms?: number
    session_id?: string
    model?: string
    cost_usd?: number
    tokens?: Tokens
  }
  session_id: string
  parent_id: string | null
  turn?: string
  seq?: number
  /** When the server took it, in epoch seconds. */
  ts?: number
}

export type WorkStep =
  | { kind: 'compaction'; text: string; phase?: 'started' | 'completed'; pre_tokens?: number }
  | { kind: 'tool' | 'progress' | 'said' | 'hook'; text: string; command?: boolean; diff?: string }
  | { kind: 'approval'; tool: string; text: string; answer: 'allow' | 'deny' | 'none'; by: AnsweredBy;
      answers?: string[]; input?: Record<string, unknown> }

export type WorkTurn = {
  attachments?: Attachment[]
  role: 'user' | 'assistant'
  text: string
  turn?: string   // the server turn this row belongs to; older rows have none
  error?: string
  steps?: WorkStep[]
  /** How many steps came before the answer. */
  answered?: number
  ms?: number
  cost_usd?: number
  model?: string
  tokens?: Tokens
}

/** An "allow for this session": a file tool by name, or one exact command. */
export type Rule = { kind: 'file' | 'command'; tool: string; command?: string; cwd?: string }

export type Running = { turn: string; session_id: string; seq: number }

export type SuiteCell = {
  id: string
  kind: 'work' | 'review' | 'planning' | 'query'
  target: string
  task: string | null
  path: string | null
  pr: number | null
  status: 'running' | 'waiting' | 'stopping' | 'completed' | 'failed' | 'stopped' | 'interrupted'
  model: string
  cell: string
  started_at: number | null
  finished_at: number | null
  prompt: string
  text: string
  error: string
  steps: { kind: string; text: string; answer?: string }[]
}
export const getSuite = (repo: string) => get('/api/suite', repo).then((r) =>
  json<{ repo: string; rows: SuiteCell[]; history_limit: number }>(r, '셀 실행 목록'))

export const workLog = (path: string) =>
  get(`/api/work/log?${new URLSearchParams({ path })}`).then((r) =>
    json<{ rows: WorkTurn[]; session_id: string; busy: boolean; running: Running | null; rules: Rule[];
      queued: string | null }>(r, '작업 기록'),
  )
export const workReset = (path: string, keep: Keep) =>
  post('/api/work/reset', { path, keep }).then((r) => json<Kept>(r, '작업 문맥 비우기'))
export const workAnswer = (body: {
  path: string; session_id: string; id: string; allow: boolean; scope: 'once' | 'session'; answers?: string[]
  picks?: (number[] | null)[]
}) => post('/api/work/answer', body).then((r) => json(r, '승인'))
export const workStop = (path: string, turn: string) =>
  post('/api/work/stop', { path, turn }).then((r) => json(r, '멈춤'))
export const workSteer = (path: string, turn: string, text: string) =>
  post('/api/work/steer', { path, turn, text }).then((r) => json(r, '끼어들기'))
export const workQueue = (body: { path: string; turn: string; text: string; model: string; effort: string; fast?: boolean }) =>
  post('/api/work/queue', body).then((r) => json(r, '대기'))
export const workUnqueue = (path: string) => post('/api/work/unqueue', { path }).then((r) => json(r, '대기 취소'))
export type WorkSettings = { bypass: boolean }
export const getWorkSettings = () => get('/api/work/settings').then((r) => json<WorkSettings>(r, '작업 설정'))
export const setWorkSettings = (body: WorkSettings) =>
  post('/api/work/settings', body).then((r) => json<WorkSettings>(r, '작업 설정'))
export const clearRules = (path: string, session_id: string) =>
  post('/api/work/rules/clear', { path, session_id }).then((r) => json(r, '세션 허용 해제'))

const workError = (t: string): WorkEv => ({ kind: 'error', text: t, meta: {}, session_id: '', parent_id: null })

export async function workSay(
  body: { path: string; text: string; model: string; effort: string; fast?: boolean },
  onEvent: (ev: WorkEv) => void,
): Promise<void> {
  await events(await post('/api/work/say', body), onEvent, workError)
}

/** Reattach to a turn after the last `seq` seen. `gone` when the server holds
 *  another turn by now (410): the record is the thing to read then. */
export async function workEvents(
  path: string, turn: string, after: number, onEvent: (ev: WorkEv) => void, signal?: AbortSignal,
): Promise<'gone' | void> {
  const res = await get(`/api/work/events?${new URLSearchParams({ path, turn, after: String(after) })}`, undefined, signal)
  if (res.status === 410) return 'gone'
  await events(res, onEvent, workError)
}
