import { get, json, post, scoped, type ChoiceQuestion } from '@/lib/api'
import { request } from '@/lib/mobile'
import type { Run as UiRun } from '@/components/UiImprove'

/** A `choices` question answered, as the owner saw it (`oneshot_tell.Asked`). */
export type Answered = ChoiceQuestion & { answer: string; picked: number[] | null }   // `picked`: null when typed

/** The oneshot run's data past S1 and its requests (`tool/main/oneshot_spec.py` `view`). */

export type Decision = { approve?: boolean; edit?: string }
// A web app's feature names its served endpoints; an Android app's names its core parts.
export type Feature = { id: string; name: string; class: Freq; why: string; endpoints?: string[]; parts?: string[]; kinds?: string[] }
export type Freq = 'every' | 'sometimes' | 'rarely' | 'never'
/** What the owner gives an outside call (`oneshot_needs.shown`): a secret's value never comes back, only `given`. */
export type Need = { id: string; what: string; kind: 'secret' | 'account' | 'tool' | 'file'; env?: string; calls: string[]; given: boolean; leaked?: boolean; unsure?: boolean; launch?: boolean; started?: string[] }
/** A program a PC app's stack runs on this PC, and how a CI runner gets it (`oneshot_profile.tools_of`). */
export type Tool = { name: string; setup?: string | { run: string } | { uses: string; with?: Record<string, string> } }
/** A tool with its whole setup, as the owner confirms it: the setup's kind named, then its value, an action's
 *  inputs included, each a string the server checked (`oneshot_profile.tools_of`), quoted so an empty or spaced
 *  value shows as it is. A command reading `preinstalled` never looks like a preinstalled tool. */
export const toolText = (t: Tool) => `${t.name} — ${t.setup === undefined ? 'CI 설치 방법 없음'
  : typeof t.setup === 'string' ? 'CI 이미지에 있음'
  : 'run' in t.setup ? `명령: ${t.setup.run}`
  : `액션: ${[t.setup.uses, ...Object.entries(t.setup.with ?? {}).map(([k, v]) => `${k}=${JSON.stringify(v)}`)].join(', ')}`}`
export type Palette = { id: string; name: string; colors: Record<string, string> }
export type Gate = { round: number; decisions: Record<string, Decision>; marks?: Record<string, string>; palette?: string }
/** A review's brief for the owner (`oneshot_brief.shown`): always the gate's `source`, which every submission carries;
 *  the brief's sections and confirmation lines (`lines`: key → the items it covers) when one was written for this
 *  gate, else why the review shows its full sheet. */
export type Brief = {
  source: string; sections?: { name: string; text: string }[]; confirm?: { key: string; text: string }[]
  lines?: Record<string, string[]>; failed?: string
  /** R2 and R3: pictures by confirmation line, or by section (R3's `화면`: the first screen before and after). */
  pictures?: Record<string, string[]>
}
export type Talk ={ role: 'owner' | 'agent'; text: string; choices?: ChoiceQuestion | { questions: ChoiceQuestion[] } | null }
/** The models a run picks at its start and may change while stopped (`tool/main/oneshot.py` `Models`); a run from
 *  before them has none, and one from before plan 21 has no `critic`. */
export type Role = { model: string; effort: string }
/** `research`, the deep search, is set only on a lost provider's card; empty, it is its settings' model. */
export type Models = Record<'spec' | 'build' | 'review' | 'critic' | 'evaluator', Role> & { research?: Role }
export const ROLE = { spec: '명세', build: '구현', review: '리뷰', critic: '화면 비평', evaluator: '루프 평가' } as const
/** A `provider` stop (plan 21c, `oneshot_switch.lost`): the provider gone, the run's roles on it, the provider
 *  still logged in (`other`, null when none is) and, for each of those roles, a model of it. */
export type Lost = { provider: string; roles: string[]; other: string | null; suggested: Record<string, Role> }
export const NO_ROLE: Role = { model: '', effort: '' }
/** Only optional roles have defaults: the Review Loop settings for review, opus for
 *  the critic, the deep search's settings for the deep search. */
const DEFAULT_NAME: Partial<Record<keyof Models, string>> = {
  review: '리뷰 설정 따름', critic: 'opus · high (기본)', research: '딥서칭 설정 따름',
  evaluator: '자동 · Astra 6.3 또는 Gemini',
}
export const modelName = (role: keyof Models, m: Role = NO_ROLE) =>
  `${m.model === 'claude:default' ? 'Claude 기본' : m.model || DEFAULT_NAME[role] || '모델 미선택'}${m.effort ? ` · ${m.effort}` : ''}`
export type SlicePlan = {
  id: string; title: string; walking_skeleton: boolean; depends_on: string[]
  modules: string[]; requirements: string[]; verify: { smoke: string[]; measure: string[] }
  tests?: string[]; contract?: string[]
}
export type Slice = SlicePlan & {
  status: 'queued' | 'active' | 'measure' | 'review' | 'merging' | 'merged' | 'paused' | 'stopped'
  stage: string; working?: string | null; stopped?: SpecSummary['stopped']; superseded_by?: string
  pr?: { number: number; url: string } | null; review?: { verdict: string } | null
}
export type RescueOptions = {
  checkpoint?: string; core?: string[]; place?: string[]; add?: string[]; drop?: string[]
  commit_dirty?: boolean; adopt_drift?: boolean; slice_merge?: boolean; close_pr1?: boolean
}
export type RescuePreview = {
  digest: string; blockers: string[]; checkpoint?: string; reason?: string
  core?: SlicePlan; follow_ups?: SlicePlan[]; files?: string[]
  active_turn: { running: boolean; working: string | null; turn: string; can_stop: boolean; pause_pending: boolean }
  checkpoints: string[]; modules: string[]; available_files: string[]; placements: Record<string, string>
  warnings: { dirty: string[]; blob_diffs: string[]; unmapped_cases: string[]; unassigned_tests: string[] }
  needs_repin: boolean; defaults: { slice_merge: boolean; close_pr1: boolean }
}
export type RefusalInfo = {
  role: string; blocks: string[]; reason: string; saved_path: string
}
export type ReqConfirmItem = {
  id: string; risk: 'edit' | 'remove'; kinds: string[]
  title: string; change_summary: string; before_plain: string; after_plain: string; postconditions_note: string
  before_text: string; after_text: string; before_status: string; after_status: string
  before_postconditions: string[]; after_postconditions: string[]
  lost_postconditions: string[]; added_postconditions: string[]
}
export type ReqConfirmView = {
  asked: string; role: string; blocks: string[]; saved_path: string; raw_reason: string
  plain_status: 'polishing' | 'ready' | 'fallback'; items: ReqConfirmItem[]
}
export type SpecSummary = {
  run?: string
  active_slice?: string; slice_stopped?: boolean
  repo: string; stage: string; working: string | null; waits: boolean; kind?: string; kinds?: string[]
  /** `counted`: the critiques a cap stop reached (`oneshot_critique`); `turn`: the work-log turn that asked. */
  stopped: { reason: string; detail: string; counted?: number; turn?: string; review_key?: string | null;
    refusal?: RefusalInfo; choices?: ChoiceQuestion | { questions: ChoiceQuestion[] } | null } | null
}
export type Reading = { round: number; seconds: number | null; opened: string[]; edited: string[] }
export type RunSummary = {
  sentence: string; pr: { number: number; url: string; branch: string } | null; critiques: number; looks: number
  gates: { gate: string; rounds: number; edited: string[]; reading: Reading[] }[]
  spend: Spend
  /** An Android app's debug APK on a draft prerelease (`oneshot_pr.released`), or why it is not there. */
  apk?: { url?: string; name?: string; error?: string } | null
  installer?: { url?: string; name?: string; error?: string } | null
  /** Each outside call, the gate runs that reached it, and the planned tests CI skips for its secret. */
  calls?: Call[]
  /** Whether the product repository has CI, which skips the tests that need a secret. */
  ci?: boolean
}

/** One outside call on the card (`oneshot_calls.summary`). */
export type Call = { id: string; target: string; runs: number; tests: string[] }
/** One backend review verdict on a HEAD (`oneshot_review.decided`). */
/** One backend review; `added` is the reviewed diff's added lines, `focus` `narrow` when the round read what
 * changed since the last one because the repairs did not converge (`oneshot_review.ruled`). */
export type Review = {
  verdict: 'approve' | 'refuse'; head: string; ts?: number; added?: number; focus?: 'full' | 'narrow'
  findings: { location: string; severity: string; reason: string; evidence?: string; area?: string; repro?: string; device?: unknown }[]
}
/** One look at the built screens (`oneshot_critique.judged`); `clean` has no high finding. */
export type Critique = {
  look: number; head: string; clean: boolean; ts?: number; kind?: string
  findings: { route: string; viewport: string; state: string; what: string; severity: string }[]
}
/** One phone the run's own ADB server lists (`android_phone.listed`). */
export type Handset = { serial: string; state: string; model: string; transport?: 'usb' | 'wifi' }
/** What a phone round installed and whether it is gone again (`oneshot_phone.recorded`). */
export type Owned = {
  serial: string; model: string; packages: string[]; state: string; left: string[]; unsure?: string[]; dump?: boolean
}

/** What the card says of one record a phone round may have left (`oneshot_phone.owning`): the apps still owed and
 * the hierarchy dump still owed, each whenever it is, so one never hides the other. */
export function ownedNotice(r: Owned): string {
  const apps = r.state === 'unsure'
    ? `이 실행의 앱이 있지만, 이 실행이 설치를 마쳤는지 확인하지 못해 지우지 않았다: ${(r.unsure ?? []).join(', ')}. `
      + '필요 없으면 휴대폰에서 직접 지우고 [휴대폰 찾기] 를 누른다.'
    : ['owning', 'pending'].includes(r.state)
      ? `이 실행이 설치한 앱이 남아 있다: ${(r.left.length ? r.left : r.packages).join(', ')}. `
        + '그 휴대폰을 연결하고 [휴대폰 찾기] 를 누르면 지운다.'
      : ''
  const dump = r.dump
    ? '화면 검사가 읽은 화면 계층 파일이 남아 있다. 비밀 값을 담았을 수 있다. 그 휴대폰을 연결하고 [휴대폰 찾기] 를 누르면 지운다.'
    : ''
  return [apps, dump].filter(Boolean).join(' ')
}
/** The phone round before R3 (`oneshot_phone`): `waiting` for the owner's pick, then its last outcome. */
export type PhoneRound = {
  status: string; detail?: string; serial?: string; keep?: boolean; emulator?: boolean; round?: number; model?: string
  findings?: { screen: string; state: string; what: string; severity: string }[]
  timing?: { frames: number | null; janky_percent: number | null; p50_ms: number | null; p90_ms: number | null }
  memory_kb?: number | null
}
/** What the owner approves for the owner's desktop round (`oneshot_pc.plan`), and the approval it records. */
export type PcPlan = {
  attempt: string; head: string; build: string; freeze: string; checks: string[]; starts: string[]
  captures: { check: string; by: 'round' | 'app'; kind: 'window' | 'surface'; reads: string }[]
}
export type PcApproval = PcPlan & { surface: boolean; ts: number }
/** One check's result in the owner's desktop round (`oneshot_pc.one`, `judged`). */
export type PcResult = { status: 'passed' | 'failed' | 'pending' | 'judge'; why?: string }
/** The owner's desktop round before R3 (`oneshot_pc`): `waiting` for the owner's approval, `running` once approved,
 *  then `passed`, or `waiting` again with the last round's outcome (`last`). */
export type PcRound = {
  status: string; detail?: string; approval?: PcApproval
  /** The approval the running round used up as it started. */
  ran?: PcApproval
  last?: { status: string; detail?: string; results?: Record<string, PcResult> } | null
  /** A round that passed: each check's result, kept beside the R3 hold. */
  results?: Record<string, PcResult>
}
/** One step the owner takes, in one window (`oneshot_measure.step_problem`); the build agent writes them. */
export type Step = { window: string; do: string; see: string; url?: string; copy?: string; metrics?: string[] }
export type MeasureInput = { id: string; what: string; kind: 'secret' | 'text'; env: string; guide: Step[]; given: boolean; resolve?: { kind: string } }
type Spend = {
  usd?: number; seconds?: number; calls?: number; unknown?: number
  measured_usd?: number; estimated_usd?: number; subscription_calls?: number; legacy_usd?: number
  usage?: Record<string, { turns: number; seconds: number; tools: number; searches: number
    reported?: number; partial?: number; input?: number; output?: number; cached?: number; prompt_chars: number }>
}
export type Metric = {
  id: string; what: string; unit: string; requirements: string[]; calls: string[]
  cost_tier?: 'free_deterministic' | 'free_local' | 'paid_external' | 'owner'
  pass: { op: string; value: number | boolean }; person?: boolean
}
/** One real measurement (`oneshot_measure.measure`): the server's own (`auto`), `passed` once every metric that
 *  needs no person passed, or the owner's, whose `owner` status waits for the verdict recorded in `owner`. */
export type ScenarioApproval = {
  key: string; target: string; files: ('watch' | 'listen' | 'reference')[]; criteria: string[]
  metrics: (Metric & { value: number | boolean | null; ok: boolean })[]; scores: Record<string, number>
}
export type AiEvaluation = 'auto' | 'on' | 'off'
export type MeasureRun = {
  ai_skipped?: boolean
  n: number; head: string; ts: number; chapter_id?: string; stage_passed?: boolean; status: 'stage' | 'owner' | 'passed' | 'episodes' | 'failed' | 'input' | 'stale' | 'infra_degraded'; code?: number | null
  mode?: 'auto' | 'owner'
  /** Plan 18: the episode it started from, each episode it ran in order, and the one it stopped at. */
  from?: string; episodes?: { id: string; ok: boolean; ai_skipped?: boolean; owner?: { approve: boolean; note: string }
    latency_retry?: { max_step_seconds: number; timings: Record<string, number> }
    eye?: MeasureRun['eye']; ear?: MeasureRun['ear']; error?: string }[]; episode?: string | null
  metrics?: (Metric & { value: number | boolean | null; ok: boolean })[]; notes?: string; error?: string
  input_error?: { input: string; why: string }; clips?: string[]; tail?: string
  owner?: { approve: boolean; note: string; ts: number }; comment_error?: string
  ear?: { model: string; windows: number; confirmed_windows?: number; majors: number; minor: number; usd?: number; episode?: string
    major?: { start: number; end: number; kind: string; original: string; output: string; heard?: string; why?: string }[]
    scores?: Record<string, number> }
  eye?: { model: string; backend: 'native_video' | 'frame_sequence' | 'frames_audio' | 'image' | 'ui' | 'text'; windows: number; confirmed_windows?: number; scores?: Record<string, number>
    episode?: string; rubric?: Record<string, string>
    major: { start: number; end: number; kind: string; stage?: string; seen: string; expected: string; watched: string }[]
    majors: number; minor: number; usd?: number }
}
export type EvalTrack = {
  id: string; index: number; what: string; minutes: number
  status: 'approved' | 'needs_owner' | 'running' | 'failed' | 'active' | 'queued' | 'ready' | 'stale' | 'stopped'
  metrics_total: number; metrics_passed: number; free_total: number; free_passed: number
  paid_total: number; paid_passed: number; owner_total: number; owner_passed: number
  evaluation_target: string; evaluation_gate: string; owner_gate_summary: string; approved_head: string | null
}
import type { LivePhase } from '@/lib/resourceLabels'
export type { LivePhase } from '@/lib/resourceLabels'
/** The measurement stage (`oneshot_measure.shown`): the plan the build agent committed, or why it does not hold. */
export type MeasureView = {
  pre_measure?: { id: string; missing: string[]; live?: LivePhase | null; run: {
    n: number; head: string; status: 'running' | 'stopped' | 'passed' | 'failed' | 'stale'
    summary?: unknown; dataset_version?: unknown; metrics?: unknown; error?: string
    exit_code?: number; unverified_artifacts?: string[]
    artifacts: { id: string; path: string; bytes: number; sha256: string }[]
  } | null }[]
  tracks?: EvalTrack[]
  stage_test?: { chapter_id: string; head: string; ts: number; stage_passed: boolean; error?: string; input_error?: MeasureRun['input_error'] } | null
  smoke_status?: { id: string; owns: number; minutes: number; cached: boolean; verified?: boolean; log_tail: string }[]
  cut_measures?: { n: number; head: string; ts: number; mode?: string; episode?: string | null; reason?: string; error?: string }[]
  owner_approval?: { n: number; head: string; ts: number; note: string; stale: boolean } | null
  contract_summary?: { cases: number; files: number; after_measure: Record<string, string[]> }
  eval_spend?: { eval_usd: number; measured_usd: number; estimated_usd: number; subscription_calls: number; unknown_calls: number; legacy_usd?: number }
  plan: { dev_ui?: { mode: string }; serve?: { command: string; health: string }; app?: { health: string }; measure: { command: string }
          pre_measure?: { id: string; what: string; env: string[]; calls: string[] }[]
          inputs: MeasureInput[]; during: Step[]; metrics: Metric[]; clips: boolean
          /** Plan 23: what the server's ear hears, or why the output makes no sound. */
          listen?: { what: string } | { silent: string }
          watch?: { what: string } | { no_video: string }
          episodes: { id: string; what: string; metrics: string[]; minutes: number
            evaluation?: { target: string; gate: string; criteria: string[]; min_score?: number; retry?: string | string[]; ai_skipped?: boolean } }[] } | null
  error: string; runs: MeasureRun[]; pr: { number: number; url: string } | null; head: string
  /** A complete automated pass can go directly to a verdict, with a live rerun still available. */
  next: 'auto' | 'owner' | 'decide' | 'review'
  /** The most recent failed episode. Its retry rule determines the next starting point. */
  episode_from?: string | null
  /** The measurement running now (`oneshot_kept.shown`): its number, whose, its start in epoch seconds, while its
   *  script runs when its episode began (`cut`; only output silent for the episode's `minutes` cuts it), and once it ended (`ended`, the report being collected); null while the
   *  server still sets it up. */
  // `gpu`, while the measurement waits in the machine's GPU queue: the places ahead, or once at the head what it
  // waits for (the lease, the last job's processes, free memory); absent once the launch may go
  running?: { n: number; mode: 'auto' | 'owner'; ts: number; cut: number | null; ended: boolean; gpu?: number | string | null
    live?: LivePhase | null; episode?: string; chapter_id?: string; approval?: ScenarioApproval } | null
}
/** An area the builder and the review could not both meet (`oneshot_review.conflicted`). */
export type ArbiterOption = { label: string; summary: string; keep: Keep; note: string }
export type Conflict = {
  key: string; area: string; why: 'replaced' | 'answered' | 'stalled'
  findings: { location: string; severity: string; reason: string; evidence?: string; breaks?: string[] }[]
  answers: { round: number; location: string; evidence: string; test: string; breaks: string[] }[]
  arbiter_note?: string; arbiter_error?: string; arbiter_options?: ArbiterOption[]
}
export type Keep = 'review' | 'build' | 'owner'
/** The turn running now (`oneshot.turned`, `oneshot_build.send`): a work turn carries `turn`. */
/** A model call's progress (`oneshot.ask`): when it last moved, what it last did, how much answer it wrote, and
 * the provider's capacity wait while the host holds the call ("" once the model moves again). */
type Experiment = {
  round: number; stage: string; method: 'reuse' | 'boundary' | 'simplify' | 'alternative'
  budget: number; targets: string[]; incumbent: string; explore: boolean
}
type Evidence = Experiment & {
  ts: number; head: string; seconds: number; tokens: number | null; partial?: boolean; probe?: string
  verdict: 'accepted' | 'rejected' | 'interrupted' | 'pending' | 'blocked'
  evaluation?: { level: number; evidence: string; failed?: string[] } | null
  checks?: { suite?: 'full' | 'review'; count?: number; skipped?: number; red?: number[] }
}
export type Inflight = {
  experiment?: Experiment
  /** `model`: the id the turn was sent to, whatever its provider; older runs may omit it. */
  role: string; model?: string; effort?: string; sent: number; seen?: number; turn?: string
  moved?: number; doing?: string; wrote?: number; waiting?: string
}

export type BudgetGuide = {
  why: string; what: string; models: string[]; usage: string
  criteria: string; positive: string; negative: string
}
export type BudgetCategory = {
  id: string; kind: 'pre_measure' | 'episode'; label: string; summary: string
  estimated_usd: number; spent_usd: number; approved_usd?: number | null
  estimated: boolean; estimated_calls: number; models: string[]; guide: BudgetGuide
}
export type BudgetView = {
  slice: string; plan_fingerprint: string
  status: 'free_only' | 'approved' | 'redesigning' | 'needs_approval' | 'budget_exhausted'
  needs_approval: boolean; trigger: '' | 'new_plan' | 'budget_exhausted'; has_paid_eval: boolean
  estimated_total_usd: number; approved_total_usd?: number | null; spent_total_usd: number
  categories: BudgetCategory[]; guide: BudgetGuide; hints: { id: string; label: string }[]
  redesign?: { status: string; direction: string; target_total_usd: number; hints: string[]; note: string } | null
}
export type BudgetApplyPayload = {
  plan_fingerprint: string; budgets: Record<string, number>; hints: string[]; note: string
}

export type StopPolicy = {
  reason: string
  can_resume: boolean
  can_tell_design: boolean
  can_tell_defect: boolean
  can_research: boolean
  decision_required: boolean
  notice: string
}
export type FakeReviewItem = {
  file: string; location: string; fake: string; reason: string; evidence: string
  area: string; breaks: string[]; target_files: string[]; helper_file?: string; owner_slice?: string; design_conflict?: boolean
}
export type FakeReviewView = {
  head: string; round: number; kind: 'repeat' | 'upstream'
  auto_attempted: boolean; owner_slice?: string | null; remaining_count?: number
  items: FakeReviewItem[]; other_indices: number[]
  has_other_findings: boolean; other_count: number; trapped_defects_count: number
}
export type Inspection = { open: boolean; attached_to_measurement: boolean; head: string | null; url: string | null }
export type RevisionPreview = {
  branch: string; digest: string; current: string; base: string; head: string; files: string[]; pending: string[]; slices: string[]
}
export type ProposalOption = {
  id: string; label: string; summary: string; tradeoff: string; recommended?: boolean
  action_scope: 'design' | 'fixtures' | 'plan' | 'timing' | 'keep_strict'; instruction: string
}
export type ProposalCard = {
  card_id: string; escalation_ts: number; scope: string; reason_code: string
  plain_status: 'polishing' | 'fallback' | 'ready'; title: string; problem_plain: string; evidence_plain: string
  options: ProposalOption[]; technical_details: Record<string, unknown>
}
export type SpecView = SpecSummary & {
  exclusion_conflict?: string
  dev_lock?: { required: boolean; configured: boolean }
  design_review?: string | null
  req_confirm?: ReqConfirmView | null
  stop_policy?: StopPolicy | null
  fake_review?: FakeReviewView | null
  budget?: BudgetView | null
  /** Where the run's work turns go: the screen follows them as maintenance does. */
  worktree?: string
  /** The server's caps on a stage's tries. */
  limits?: { attempts: number; refusals: number; critiques: number }
  /** A higher model's design change the run stopped on, held for the owner (`oneshot_stuck.proposal`). */
  maintenance?: { can_resume: boolean; can_check: boolean; can_confirm_ready: boolean; needs_server_update: boolean
    reason: string; target: string; handoff_id?: number | null } | null
  auto_co_evolutions?: { ts: number; scope: string; targets: string[]; summary: string }[]
  proposal?: { ts: number; card?: ProposalCard | null; text: string; limit?: number; blocks_resume?: boolean; fixtures_only?: boolean; pin_conflict?: boolean; condition: string; scope?: string
    kind?: string; requires_update?: boolean
    editing?: 'needed' | 'running' | 'ready' | 'failed'; original?: string; edit_error?: string; pin_details?: string } | null
  /** No turn runs: stopped before the PR, or past it with the work stopped (`oneshot_switch.switchable`). */
  switchable?: boolean
  /** Stopped, with a worker still ending or a turn holding the worktree: the switch waits, so the screen reads on. */
  ending?: boolean
  lost?: Lost | null
  oneshot: {
    run?: string; slices?: Slice[]; screen?: { branch: string }
    features?: Feature[] | null
    revision?: RevisionPreview & { checkpoint: string }
    source_exclusions?: { ts: number; terms: string[]; env?: string[] }[]
    fixes?: (Slice & { slice: string; resume_slice: string })[]
    auto_merge?: { run: string; r1_round?: number; rescue?: true }
    slice_merge?: { run: string; r1_round?: number; rescue?: true; auto_merge: false }
    rescue?: { from_head: string; pr1_close_error?: string }; built_head?: string; tests_head?: string; review_head?: string | null
    pause_for_rescue?: boolean
    ai_eval?: AiEvaluation
    sentence: string; models?: Partial<Models>; talk?: Talk[]; attempts?: number; critiques?: Critique[]
    /** The model each role's last accepted turn ran on. */
    answering?: Record<string, Role | null>
    /** Why a build turn repairs the run: at the measurement, a repair that stays there (plan 13). */
    fix?: string | null
    /** How many measurements there were when an input last changed: one before it was of an older value. */
    input_since?: number
    measure_restart_after?: number
    intent?: { kind?: string; kinds?: string[] }
    /** How many `critiques` came before the count against the cap restarted (a resume, an R3 fix). */
    critique_base?: number
    /** Several kinds: where a kind's own count restarted after its cap stop. */
    critique_bases?: Record<string, number>
    rrsi?: { selected?: string; history: Evidence[] }
    inflight?: Inflight | null; reviews?: Review[]; refused?: number; cases?: string[][]
    /** The owner's words mid-build: waiting for the design, and each set the design was rewritten from. */
    tell_pending?: { text: string; stage: string; answers?: boolean; review_key?: string }[]
    retold?: { words: string[]; changed: string[]; ts: number; review_key?: string; plan?: string }[]
    /** Defects the owner reported (`oneshot_tell.reported`): never through the design; waiting for a build turn. */
    defects_pending?: { text: string; ts: number }[]
    /** The owner's deep search (`oneshot_research`): researched and rebutted until it converges or four rounds. */
    research?: Research | null
    /** The server's automatic deep search (`oneshot_escalate`), isolated from the owner's manual `research`. */
    auto_research?: Research | null
    spend?: Spend
    /** The gate runs that reached each outside call (`oneshot_calls.reached`), by call id. */
    calls?: Record<string, number>; design?: { slices?: SlicePlan[]; outside?: { id: string; target: string }[] }
    stack?: { part: string; choice: string; why: string; status: string; tools?: Tool[] }[]
    r1?: Gate; r2?: Gate; r3?: Gate; front?: { tokens: { palettes: Palette[] } }; phone?: PhoneRound; pc?: PcRound
    owed?: { id: string; kind: string; source?: string; requirement: string; check: string }[]
    reading?: Record<string, { round: number; seconds: number | null; opened: string[]; edited: string[] }[]>
    conflicts?: Conflict[] | null
  rulings?: Record<string, { area: string; keep: Keep; note: string; round: number; by?: 'arbiter' | 'owner'; verification?: string[]; alternatives?: string[] }>
  }
  measure?: MeasureView
  requirements?: { id: string; text: string; status: string; kinds?: string[] }[]
  sheet?: string; items?: string[]; brief?: Brief
  /** The design's needs, and every `env` Credential Manager holds a secret of this repository under. */
  needs?: Need[]; secrets_kept?: string[]
  measure_secrets?: { head: string; inputs: MeasureInput[] }
  // Several kinds: `kinds` is set, and `first_screen` holds one line for each kind.
  board?: { interactive?: boolean; features: Feature[]; first_screen: string | Record<string, string> | null; frequency: Record<string, Freq>
            kinds?: { id: string; name: string }[] }
  front_sheet?: string; front_items?: string[]; front_brief?: Brief
  ui_run?: UiRun | null
  r3_sheet?: string; r3_items?: string[]; r3_brief?: Brief
  summary?: RunSummary
  /** A phone round's cleanup that has not finished: shown until that phone is listed again. */
  phone_owned?: Owned[]
  /** At `pc`: what the owner approves, the approval while it stands, and the checks that stay pending. */
  pc_plan?: PcPlan; pc_approved?: PcApproval | null; pc_unrun?: string[]
}

/** Whether the stage's own screen shows (`OneshotMeasure` `Owner`), its stop included: a stop at the measurement (a
 *  wrong input, the owner's stop, a restart) shows above its steps, and [실측 시작] starts it again with no [재개]
 *  first. Any other stop shows as every stage's does, a repair's at the measurement too: its [재개] sends the build. */
export const owns = (v: SpecView) => v.stage === 'measure' && !!v.measure
  && (!v.stopped || ['measure', 'measure-input'].includes(v.stopped.reason)
      || v.stopped.reason === 'restart' && !v.oneshot.fix)
  || v.stage === 'conflict' && !v.working && !v.stopped

/** A deep-search request's state (`oneshot_research.run`): each round's design word and the critic's verdict. */
export type Research = {
  direction: string; ts: number; state: 'dossier' | 'research' | 'rebut' | 'done' | 'failed' | 'stopped' | 'applied'
  error?: string | null; converged?: boolean
  rounds: { n: number; word: string; verdict?: { converged: boolean; items: string[] } }[]
}
/** The deep search's researcher and critic (`oneshot_research.settings`); empty is the default (Astra, the design model). */
export type DeepSettings = { deep_model: string; deep_effort: string; rebut_model: string; rebut_effort: string }
export const getDeepSettings = () => get('/api/oneshot/research/settings').then((r) => json<DeepSettings>(r, '딥서칭 설정'))
export const setDeepSettings = (body: DeepSettings) =>
  post('/api/oneshot/research/settings', body).then((r) => json<DeepSettings>(r, '딥서칭 설정'))
export const base = (repo: string) => `/api/oneshot/spec/${repo}`
const answer = (r: Response) => json<SpecView>(r, '원샷 명세')
export const oneshotSpecs = () => get('/api/oneshot-specs').then((r) => json<{ specs: SpecSummary[] }>(r, '원샷 명세 목록'))
export type ChapterArtifact = { name: string; path: string; kind: 'audio' | 'video' | 'image' | 'text' | 'json'; summary: string }
export type ChapterItem = {
  description?: string; parent?: string; standalone?: boolean; percent?: number
  readings?: {id: string; ok: boolean; value: number | boolean | null; previous?: number | boolean | null}[]
  id: string; title: string; episode?: string; smoke_stage?: string; depends_on: string[]; derived: boolean
  state: 'resolved' | 'root_cause' | 'cascaded' | 'running' | 'pending'; blocked_by?: string
  owns: string[]; metrics: string[]; failed_metrics: string[]; summary: string; error: string; artifacts: ChapterArtifact[]
}
export type FocusCase = {
  id: string; chapter_id: string; episode_id?: string | null; title: string; symptom: string
  slice: { start_s?: number | null; end_s?: number | null; query: string; items: string[] }
  source_run_n: number | null; status: 'active' | 'passed' | 'archived'; created_at: number
}
export type ChaptersView = {
  feedback?: { text: string; chapter_id?: string; ts: number }[]
  triage_required?: boolean
  last_diagnosis?: { root_cause: string; ambiguous: boolean; why: string; checked_upstream: {node: string; evidence: string; verdict: string}[] }
  generation?: 'ready' | 'generating' | 'failed' | 'historical' | 'fallback'
  pages?: { episode: string; parent: string | null; title: string; diagram: string; ids: string[]; nodes: Record<string, string> }[]
  run_n: number | null; head: string; derived: boolean; root_cause: string | null; resolved_count: number; total_count: number
  chapters: ChapterItem[]; focus_cases: FocusCase[]; pinned_cause: string | null
}
const chapterResponse = (r: Response) => json<ChaptersView>(r, '파이프라인 챕터')
const chapterRun = (n?: number | null) => n ? `?run_n=${n}` : ''

export const api = {
  inspection: (repo: string, action?: 'open' | 'close', head?: string) => {
    const url = `${base(repo)}/dev-ui`
    return (action ? post(`${url}/${action}`, { head }) : get(url)).then(r => json<Inspection>(r, '개발자 점검 창'))
  },
  devLock: (repo: string, pin?: string) =>
    post(`${base(repo)}/dev-lock`, pin ? { pin } : undefined, pin ? 'POST' : 'DELETE')
      .then(r => json<{configured: boolean}>(r, '개발자 잠금')),
  chapters: (repo: string, n?: number | null) => get(`${base(repo)}/chapters${chapterRun(n)}`).then(chapterResponse),
  chapterTest: (repo: string, head: string, chapter_id?: string) =>
    post(`${base(repo)}/chapters/test`, {head, chapter_id}).then(answer),
  chapterArtifactUrl: (repo: string, n: number, chapter: string, name: string) =>
    `${base(repo)}/chapters/${n}/${chapter}/artifact/${encodeURIComponent(name)}`,
  addFocusCase: (repo: string, body: Omit<FocusCase, 'id' | 'created_at' | 'status'> & { pin_as_root_cause?: boolean }) =>
    post(`${base(repo)}/chapters/focus`, body).then(chapterResponse),
  updateFocusCase: (repo: string, id: string, patch: Partial<Pick<FocusCase, 'status' | 'title' | 'symptom' | 'slice'>>, n?: number | null) =>
    post(`${base(repo)}/chapters/focus/${id}${chapterRun(n)}`, patch, 'PATCH').then(chapterResponse),
  deleteFocusCase: (repo: string, id: string, n?: number | null) =>
    post(`${base(repo)}/chapters/focus/${id}${chapterRun(n)}`, undefined, 'DELETE').then(chapterResponse),
  pinChapterCause: (repo: string, run_n: number, chapter_id: string | null, note?: string) =>
    post(`${base(repo)}/chapters/pin-cause`, { run_n, chapter_id, note }).then(chapterResponse),
  view: (repo: string) => get(base(repo), repo).then(answer),
  async viewIfChanged(repo: string, etag = '', signal?: AbortSignal) {
    const url = base(repo)
    const headers = await scoped(url, repo)
    if (etag) headers['If-None-Match'] = etag
    const response = await request(url, { headers, signal, cache: 'no-store' })
    const tag = response.headers.get('ETag')
    if (response.status === 304) return { unchanged: true as const, etag: tag ?? etag }
    return { unchanged: false as const, view: await answer(response), etag: tag ?? '' }
  },
  rescuePreview: (repo: string, options: RescueOptions) => {
    const query = new URLSearchParams()
    if (options.checkpoint) query.set('checkpoint', options.checkpoint)
    if (options.adopt_drift) query.set('adopt_drift', 'true')
    for (const key of ['core', 'place', 'add', 'drop'] as const)
      options[key]?.forEach(value => query.append(key, value))
    return get(`${base(repo)}/rescue${query.size ? '?' + query : ''}`, repo).then(r => json<RescuePreview>(r, '조각 분리 미리보기'))
  },
  pauseRescue: (repo: string, pause: boolean, turn: string) =>
    post(`${base(repo)}/rescue/pause`, { pause, turn }, 'POST', repo).then(answer),
  rescue: async (repo: string, body: RescueOptions & { digest: string; mode: 'now' | 'stop_and_apply'; turn: string }) => {
    const r = await post(`${base(repo)}/rescue`, body, 'POST', repo)
    if (r.status === 409) {
      const { detail } = await r.json()
      throw new Error(Array.isArray(detail) ? detail.join('\n') : detail)
    }
    return answer(r)
  },
  say: (repo: string, text: string) => post(`${base(repo)}/say`, { text }).then(answer),
  revision: (repo: string, branch: string) =>
    get(`${base(repo)}/revision?branch=${encodeURIComponent(branch)}`, repo).then(r => json<RevisionPreview>(r, '변경 미리보기')),
  integrate: (repo: string, plan: RevisionPreview, text: string) =>
    post(`${base(repo)}/revision`, { branch: plan.branch, digest: plan.digest, text }, 'POST', repo).then(answer),
  exclude: (repo: string, run: string, terms: string[]) => post(`${base(repo)}/exclusions`, { run, terms }).then(answer),
  // The owner's words to the build agent mid-build (`oneshot_tell.tell`).
  // `asked`: the work-log questions the words answer, each with its options (`oneshot_tell.Asked`); `turn`: theirs.
  // `defect`: a fault the owner saw in the program, which goes to the build agent and never through the design model.
  tell: (repo: string, text: string, asked?: Answered[], turn?: string, defect = false) => post(`${base(repo)}/tell`, {
    text, turn: turn ?? '', defect, asked: asked?.map((q) => ({ header: q.header ?? '', question: q.question, answer: q.answer, picked: q.picked,
      options: q.options.map((o) => ({ label: o.label, note: o.note ?? '', preview: o.preview ?? '' })) })) ?? [] }).then(answer),
  // [지금 반영]: the words a parked run holds, taken in now (`oneshot_tell.apply`).
  applyTell: (repo: string) => post(`${base(repo)}/tell/apply`, {}).then(answer),
  // [결함 보고로 돌리기]: the words waiting for the design, reported as defects instead (`oneshot_tell.as_defects`).
  defectsTell: (repo: string) => post(`${base(repo)}/tell/defects`, {}).then(answer),
  // A stuck run (`oneshot_stuck`): its running work turn stopped, and a held proposal put into the design.
  // `turn`: the work turn the screen shows (`inflight.turn`); the server refuses a later one on the same tree.
  stop: (repo: string, turn: string) => post(`${base(repo)}/stop`, { turn }).then(answer),
  proposalDecide: (repo: string, card: ProposalCard, option_id: string, note: string) =>
    post(`${base(repo)}/proposal/decide`, { ts: card.escalation_ts, card_id: card.card_id, option_id, note }).then(answer),
  proposalApply: (repo: string, ts: number, text: string, mode?: 'maintenance' | 'build') =>
    post(`${base(repo)}/proposal/apply`, { ts, text, mode }).then(answer),
  proposalShorten: (repo: string, ts: number, retry = false) => post(`${base(repo)}/proposal/shorten`, { ts, retry })
    .then(r => json<Pick<SpecView, 'proposal'>>(r, '제안 수정')),
  // A deep search (`oneshot_research`): asked, resumed after a stop, and its answer put into the design.
  research: (repo: string, text: string) => post(`${base(repo)}/research`, { text }).then(answer),
  researchResume: (repo: string, auto = false) => post(`${base(repo)}/research/resume`, auto ? { auto: true } : {}).then(answer),
  // `ts`: the research the screen shows (`research.ts`); the server refuses another window's newer one.
  researchApply: (repo: string, ts: number) => post(`${base(repo)}/research/apply`, { ts }).then(answer),
  researchRound: (repo: string, n: number, ts: number, auto = false) =>
    get(`${base(repo)}/research/round/${n}?ts=${ts}${auto ? '&auto=true' : ''}`)
      .then((r) => json<{ research: string; rebut: string; dossier: string }>(r, '딥서칭 회차')),
  // A PC app's build part, confirmed exactly as offered (`oneshot_spec.confirm_build`).
  confirmBuild: (repo: string, part: string, choice: string, tools: Tool[]) =>
    post(`${base(repo)}/build`, { part, choice, tools }).then(answer),
  resume: (repo: string, options?: { confirm_ready: boolean; handoff_id?: number | null }) =>
    post(`${base(repo)}/resume`, options ?? {}, 'POST', repo).then(answer),
  confirmRequirements: (repo: string, asked: string, approved_ids: string[]) =>
    post(`${base(repo)}/confirm-requirements`, { asked, approved_ids }, 'POST', repo).then(answer),
  fakeDecision: (repo: string, body: { action: 'rewrite' | 'keep' | 'keep_active' | 'fix_upstream'; head: string; owner_slice?: string | null; note?: string }) =>
    post(`${base(repo)}/fake-decision`, body, 'POST', repo).then(answer),
  designReview: (repo: string, key: string, keep = false) =>
    post(`${base(repo)}/design-review`, { key, keep }).then(answer),
  // A stopped run's models (plan 21a): the next turn of each changed role starts from the server's handoff.
  switchModels: (repo: string, models: Models) => post(`${base(repo)}/models`, models).then(answer),
  board: (repo: string, frequency: Record<string, Freq>, first_screen: string | Record<string, string>, direct?: boolean) =>
    post(`${base(repo)}/board`, { frequency, first_screen, ...(direct && { direct }) }).then(answer),
  uiReopenBoard: (repo: string, rid: string) => post(`${base(repo)}/ui/reopen-board`, { rid }).then(answer),
  uiRedesign: (repo: string) => post(`${base(repo)}/ui/redesign`, {}).then(answer),
  uiAdopt: (repo: string, rid: string, cid: number) => post(`${base(repo)}/ui/adopt`, { rid, cid }).then(answer),
  decide: (repo: string, gate: string, body: object) => post(`${base(repo)}/${gate}`, body, 'POST', repo).then(answer),
  // A need given or taken back on the R1 sheet the owner sees (`source`); a kept secret removed at any stage.
  give: (repo: string, id: string, body: { value?: string; confirmed?: boolean }, source = '') =>
    post(`${base(repo)}/needs/${id}`, { ...body, source }).then(answer),
  takeBack: (repo: string, id: string, source = '') =>
    post(`${base(repo)}/needs/${id}?source=${encodeURIComponent(source)}`, undefined, 'DELETE').then(answer),
  forget: (repo: string, env: string) => post(`${base(repo)}/secrets/${env}`, undefined, 'DELETE').then(answer),
  phones: (repo: string) => get(`${base(repo)}/phone/devices`)
    .then((r) => json<{ devices: Handset[]; owned: Owned[] }>(r, '연결된 휴대폰')),
  phonePair: (repo: string, address: string, code: string) => post(`${base(repo)}/phone/pair`, { address, code })
    .then((r) => json<{ ok: boolean; address: string; detail: string }>(r, '휴대폰 페어링')),
  phoneConnect: (repo: string, address: string) => post(`${base(repo)}/phone/connect`, { address })
    .then((r) => json<{ devices: Handset[]; owned: Owned[] }>(r, '휴대폰 연결')),
  phone: (repo: string, serial: string, keep: boolean, emulator = false) =>
    post(`${base(repo)}/phone`, { serial, keep, emulator }).then(answer),
  stopPhone: (repo: string) => post(`${base(repo)}/phone/stop`, {}).then(answer),
  // The owner's one-time approval of the round exactly as `plan` showed it, whole (`oneshot_pc.approve`).
  approvePc: (repo: string, plan: PcPlan, surface: boolean) =>
    post(`${base(repo)}/pc/approve`, { plan, surface }).then(answer),
  stopPc: (repo: string) => post(`${base(repo)}/pc/stop`, {}).then(answer),
  // The real measurement (`oneshot_measure`): an input the owner got by following its steps, then the run.
  // Each names the input as shown (`env`, `kind`): a plan rebuilt since answers 409, never a value in the wrong box.
  measureGive: (repo: string, head: string, x: MeasureInput, value: string) =>
    post(`${base(repo)}/measure/inputs/${x.id}`, { value, head, env: x.env, kind: x.kind }).then(answer),
  measureTakeBack: (repo: string, head: string, x: MeasureInput) => post(
    `${base(repo)}/measure/inputs/${x.id}?${new URLSearchParams({ head, env: x.env, kind: x.kind })}`, undefined, 'DELETE')
    .then(answer),
  aiEvaluation: (repo: string, head: string, policy: AiEvaluation) =>
    post(`${base(repo)}/measure/ai-eval`, { head, policy }).then(answer),
  // `n`: the measurement whose result the screen shows, so a repair it sends is of that result and no later one.
  measureStart: (repo: string, head: string, n = 0) => post(`${base(repo)}/measure/start`, { head, n }).then(answer),
  measureStop: (repo: string) => post(`${base(repo)}/measure/stop`, {}).then(answer),
  preMeasureStart: (repo: string, head: string, id: string) =>
    post(`${base(repo)}/pre-measure/start`, { head, id }).then(answer),
  preMeasureStop: (repo: string, head: string, n: number) =>
    post(`${base(repo)}/pre-measure/stop`, { head, n }).then(answer),
  preArtifact: (repo: string, n: number, id: string) =>
    `${base(repo)}/pre-measure/${n}/artifacts/${encodeURIComponent(id)}`,
  scenarioFile: (repo: string, key: string, kind: string) => `${base(repo)}/measure/episode/${key}/${kind}`,
  scenarioDecide: (repo: string, key: string, approve: boolean, note: string) =>
    post(`${base(repo)}/measure/episode/decide`, { key, approve, note }).then(answer),
  measureDecide: (repo: string, run: MeasureRun, approve: boolean, note: string) =>
    post(`${base(repo)}/measure/decide`, { head: run.head, n: run.n, approve, note }).then(answer),
  clip: (repo: string, n: number, name: string) => `${base(repo)}/measure/${n}/clips/${encodeURIComponent(name)}`,
  rule: (repo: string, head: string, rulings: Record<string, { keep: Keep; note: string }>) =>
    post(`${base(repo)}/conflict`, { head, rulings }).then(answer),
  arbitrate: (repo: string) =>
    post(`${base(repo)}/conflict/arbitrate`, {}).then(answer),
  budgetApply: (repo: string, body: BudgetApplyPayload) =>
    post(`${base(repo)}/budget/apply`, body).then(answer),
}

// The stages in order. `talk` and `gate` wait for the owner; the rest run on their own.
export const STAGES: { id: string; label: string; kind: 'talk' | 'gate' | 'auto' }[] = [
  { id: 'spec', label: '요구 대화', kind: 'talk' }, { id: 'design', label: '백엔드 설계', kind: 'auto' },
  { id: 'r1', label: 'R1 백엔드 설계', kind: 'gate' }, { id: 'slices', label: '조각 머지', kind: 'auto' },
  { id: 'tests', label: '계약 테스트', kind: 'auto' },
  { id: 'build', label: '백엔드 빌드', kind: 'auto' }, { id: 'measure', label: '진짜 환경 실측', kind: 'gate' },
  { id: 'review', label: '백엔드 리뷰', kind: 'auto' }, { id: 'conflict', label: '충돌 중재', kind: 'gate' },
  { id: 'split', label: '기능 나누기', kind: 'auto' }, { id: 'board', label: '기능 보드', kind: 'talk' },
  { id: 'frontend', label: '화면 설계', kind: 'auto' }, { id: 'r2', label: 'R2 화면 설계', kind: 'gate' },
  { id: 'build-front', label: '프런트엔드 빌드', kind: 'auto' }, { id: 'critique', label: '화면 비평', kind: 'auto' },
  // An Android app's only (`stagesOf`): one round on the owner's phone before R3.
  { id: 'phone', label: '휴대폰 회차', kind: 'gate' },
  // A PC app's only: its `owner` checks on the owner's own desktop before R3.
  { id: 'pc', label: '주인 화면 회차', kind: 'gate' },
  { id: 'r3', label: 'R3 완성 화면', kind: 'gate' }, { id: 'pr', label: '풀 리퀘스트', kind: 'auto' },
  { id: 'done', label: '끝', kind: 'auto' },
]
// The stages a core runs through, as its sheet names it (`oneshot_sheet.core_sheet`): a web app alone has a backend.
const CORE_LABELS: Record<string, string> = { design: '핵심 설계', r1: 'R1 핵심 설계', build: '핵심 빌드', review: '핵심 리뷰' }
const cored = (kinds: readonly string[]) => kinds.length > 0 && !(kinds.length === 1 && kinds[0] === 'webapp')
export const stageLabel = (id: string, kinds: readonly string[] = []) =>
  (cored(kinds) && CORE_LABELS[id]) || (STAGES.find((s) => s.id === id)?.label ?? id)
/** The stages a run of these kinds passes through, each under its name for them: the phone round is a run's with
 *  an Android app among them, the owner's desktop round one's with a PC app, and a core's stages are named for
 *  the core. */
export const stagesOf = <T extends { id: string; label: string }>(stages: readonly T[], kinds: readonly string[] = []) =>
  stages.filter((s) => (s.id !== 'phone' || kinds.includes('android')) && (s.id !== 'pc' || kinds.includes('desktop')))
    .map((s) => ({ ...s, label: (cored(kinds) && CORE_LABELS[s.id]) || s.label }))
export const STOP: Record<string, string> = {
  rescue: '조각 분리 대기',
  budget: '예상 비용 견적서 승인 필요',
  maintenance: '유지보수 또는 환경 확인이 필요합니다',
  disk: '디스크 여유 공간이 부족하거나 비정상적인 대용량 쓰기가 감지되어 멈췄다',
  block: '진행이 멈췄습니다', restart: '서버가 다시 켜져 멈췄다', tests: '계약 테스트를 쓰지 못했다',
  gate: '빌드가 검사를 통과하지 못했다', review: '백엔드 리뷰가 라운드 상한까지 거절했다', critique: '화면 비평이 멈췄다',
  kind: '이 종류는 여기까지', rekind: '고른 종류로는 만들 수 없는 요구', toolchain: '쓰기로 한 도구가 이 PC 에 없다',
  measure: '실측이 멈췄다', 'measure-input': '실측에 넣은 값이 틀렸다', fake: '고정한 계약 테스트에 가짜가 있다',
  terminal_rejected: '등록 거부 결과를 보존하고 구현 턴을 종료했습니다',
  design_input: '설계를 이어갈 새 입력이 필요합니다',
  confirm_requirements: '기존 요구사항 변경 확인이 필요합니다',
  result_kept: '현재 결과로 종료했습니다',
  asked: '구현 에이전트가 묻는다', provider: '모델 제공자 로그인이 끊겼다',
}
/** The kinds the owner picks on the start screen (`tool/main/oneshot.py` `Start.kinds`); `soon` ones are shown off,
 *  and a `host` one only once the server says this host builds it (`oneshot_profile.HOST_ONLY`). */
export const KINDS: { id: string; label: string; note: string; soon?: string; host?: boolean }[] = [
  { id: 'webapp', label: '웹앱', note: '브라우저에서 쓴다' },
  { id: 'android', label: 'Android 앱', note: '휴대폰에 설치한다' },
  { id: 'desktop', label: 'PC 앱', note: 'Windows 에 설치한다', host: true },
]
export const kindLabel = (id: string) => KINDS.find((k) => k.id === id)?.label ?? id
export const COLUMNS: { id: Freq; label: string }[] = [
  { id: 'every', label: '늘 쓴다' }, { id: 'sometimes', label: '가끔 쓴다' },
  { id: 'rarely', label: '드물게 쓴다' }, { id: 'never', label: '화면에 없다' },
]
