import { useEffect, useState } from 'react'
import { ArrowRight, Monitor, PanelsTopLeft, Smartphone } from 'lucide-react'
import { Btn } from '@/components/Modal'
import { ModelPicker, SwitchModels } from '@/components/OneshotModels'
import { Fault, GO, Halt, Split, Title, Top } from '@/components/OneshotSpec'
import { HubMove } from '@/components/Rewire'
import { browseFolder, get, getLoopSettings, json, post, type HubPlan } from '@/lib/api'
import { remote } from '@/lib/mobile'
import { KINDS, kindLabel, NO_ROLE, type Lost, type Models, type Role } from '@/lib/oneshot'
import { cn } from '@/lib/utils'

type OneshotField = {
  options?: string[]; enabled?: string[]; text?: boolean; asked?: boolean; default: string
}
export type OneshotRun = {
  id: string
  deleting?: boolean
  unread?: boolean
  files?: { path: string }[]
  state: 'intake' | 'environment' | 'bootstrap' | 'spec'
  working: string | null
  stopped: { reason: 'block' | 'folder' | 'github' | 'connect' | 'restart' | 'kind' | 'kinds' | 'provider'; detail: string; state: string } | null
  sentence: string
  models?: Partial<Models>
  /** The model each step's last accepted turn ran on; no turn runs and the switch is open (plan 21a). */
  answering?: Record<string, Role | null>
  switchable?: boolean
  ending?: boolean   // a worker still ending after its stop: the card reads again until the switch opens
  lost?: Lost | null   // a `provider` stop: the models offered in place of the lost provider's (plan 21c)
  picked: string
  intent: { restated: string; kind: string; kinds?: string[]; name: string; users: string; first_screen: string
    unsupported?: boolean } | null
  profile: Record<string, string | number> | null
  proposed: Record<string, { value: string | number; why: string }>
  identity: { path: string; name: string; owner: string } | null
  steps: Record<string, number>
  spec: { repo: string; id: string } | null
  errors: string[]
  warnings: string[]
  schema: Record<string, OneshotField>
  steps_order: string[]
  devices?: Record<string, { label: string; width: number; height: number; dpi: number }>
  toolchain?: Toolchain
  /** On the card only: the machine's hub move confirming it approves, `checking` while the server reads it. */
  hub?: HubPlan & { checking?: boolean }
}
type Toolchain = {
  sdk: string
  pieces: { key: string; label: string; path: string; version: string }[]
  missing: string[]
  job: { state: 'idle' | 'running' | 'done' | 'failed'; step: string; error: string; log: string[] }
}

const answer = (r: Response) => json<OneshotRun>(r, '원샷')
export const api = {
  browseFolder,
  oneshotRuns: () => get('/api/oneshot').then((r) => json<{ runs: OneshotRun[]; unavailable?: Record<string, string> }>(r, '원샷 목록')),
  oneshotRun: (id: string) => get(`/api/oneshot/${id}`).then(answer),
  startOneshot: (sentence: string, path: string, models: Models, kinds: string[]) =>
    post('/api/oneshot', { sentence, path, models, kinds }).then(answer),
  answerIntent: (id: string, body: { confirm: boolean; edit?: string; name?: string }) =>
    post(`/api/oneshot/${id}/intent`, body).then(answer),
  saveProfile: (id: string, values: Record<string, string | number>, confirm: boolean, wiring = '') =>
    post(`/api/oneshot/${id}/profile`, { values, confirm, wiring }).then(answer),
  resumeOneshot: (id: string, adopt = false) => post(`/api/oneshot/${id}/resume`, { adopt }).then(answer),
  switchModels: (id: string, models: Models) => post(`/api/oneshot/${id}/models`, models).then(answer),
  toolchain: () => get('/api/oneshot-android/toolchain').then((r) => json<Toolchain>(r, 'Android 도구')),
  installToolchain: () => post('/api/oneshot-android/toolchain/install', {}).then((r) => json<Toolchain>(r, 'Android 도구 설치')),
}

/** A oneshot run's S1 parts (`docs/plans/oneshot/2-bootstrap.md`), shown in the oneshot window:
 *  the intake form, the restatement beside the owner's sentence, the
 *  environment card and the bootstrap's progress. Every stop shows its reason
 *  and `[재개]`. The server owns every rule; these parts only show and ask. */

const LABEL: Record<string, string> = {
  os_now: '지금 쓰는 OS', os_later: '다른 OS 에서도', auth: '로그인',
  visibility: 'GitHub 공개 범위', license: '라이선스', ci: 'CI',
  ui_language: '화면 언어', docs_language: '문서 언어', responsive: '화면 크기', device: '기준 기기', window: 'PC 앱 창 크기', llm: 'LLM 사용',
  github_owner: 'GitHub 소유자',
}
const LLM_LABEL: Record<string, string> = {
  none: '사용 안 함', anthropic: 'Claude', openai: 'GPT', gemini: 'Gemini', deepseek: 'DeepSeek', qwen: 'Qwen', other: '기타',
}
const STEP: Record<string, string> = {
  recheck: '이름 다시 확인', folder: '폴더', files: '기본 파일', commit: '첫 커밋', register: '앱에 연결',
  remote: 'GitHub 저장소', origin: 'origin 연결', publish: 'main push', spec: '명세 작업 공간',
}
export const STOP: Record<string, string> = {
  block: '모델 답을 쓸 수 없었다', folder: '폴더나 이름 문제', github: 'GitHub 문제', connect: '연결을 확인해야 한다',
  restart: '서버가 다시 켜져 멈췄다', kind: '이 종류는 여기까지', kinds: '이 실행은 이어 갈 수 없다',
  provider: '모델 제공자 로그인이 끊겼다',
}
const WORKING: Record<string, string> = {
  intake: '하고 싶은 것을 다시 정리하는 중…', profile: '환경 카드를 채우는 중…', bootstrap: '저장소를 만드는 중…',
}

const error = (err: unknown) => String(err instanceof Error ? err.message : err)

export type Act = (fn: () => Promise<OneshotRun>) => Promise<void>

/** One request at a time: what the server answers goes to `done`, a refusal to `fault`. */
export function useAct(done: (run: OneshotRun) => void) {
  const [fault, setFault] = useState('')
  const [busy, setBusy] = useState(false)
  const act: Act = async (fn) => {
    setFault('')
    setBusy(true)
    try {
      done(await fn())
    } catch (err) {
      setFault(error(err))
    } finally {
      setBusy(false)
    }
  }
  return { fault, setFault, busy, act }
}

export function Intake({ busy, act }: { busy: boolean; act: Act }) {
  const [showModels, setShowModels] = useState(false)
  const [sentence, setSentence] = useState('')
  const [path, setPath] = useState('')
  const [kinds, setKinds] = useState<string[]>([])   // nothing preselected: the owner picks every kind
  const [typing, setTyping] = useState(remote)
  // The kinds this host cannot build, with why (`oneshot_profile.unavailable`): a PC app off Windows. A host-bound
  // kind stays shut until the server answers, and a failed answer, or one from a server that does not say, keeps it shut.
  const [off, setOff] = useState<Record<string, string> | null>(null)
  useEffect(() => {
    const unknown = Object.fromEntries(KINDS.filter((k) => k.host).map((k) => [k.id, '이 PC 에서 만들 수 있는지 확인하지 못했다']))
    api.oneshotRuns().then((d) => setOff(d?.unavailable ?? unknown)).catch(() => setOff(unknown))
  }, [])
  const shutOf = (k: (typeof KINDS)[number]) => k.soon ?? (off ? off[k.id] : k.host ? '이 PC 에서 만들 수 있는지 확인하는 중…' : undefined)
  const picked = kinds.filter((id) => !shutOf(KINDS.find((k) => k.id === id)!))   // a shut kind is never sent
  const [models, setModels] = useState<Models>({ spec: NO_ROLE, build: NO_ROLE, review: NO_ROLE, critic: NO_ROLE, evaluator: NO_ROLE })
  // The review starts on the Review Loop's own choice, so the run fixes a named model, not "whatever it is then".
  useEffect(() => {
    getLoopSettings().then((s) => setModels((m) => m.review.model || m.review.effort ? m
      : { ...m, review: { model: s.review_model ?? '', effort: s.review_effort ?? '' } }))
      .catch(() => {})
  }, [])

  const find = async () => {
    const found = await api.browseFolder().catch(() => null)
    if (found === null) setTyping(true)
    else if (found) setPath(found)
  }

  return (
    <>
      <form className="launch-form flex flex-col gap-5" onSubmit={(e) => { e.preventDefault(); void act(() => api.startOneshot(sentence, path, models, picked)) }}>
        <label className="flex flex-col gap-1.5">
          <span className="font-semibold">만들고 싶은 앱</span>
          <textarea value={sentence} onChange={(e) => setSentence(e.target.value)} rows={4} maxLength={2000}
            placeholder="예) 독서 모임에서 읽을 책을 투표로 고르고 일정을 공유하고 싶어요."
            className={`${field} py-2 text-[15px]`} />
          {!remote && <span className="text-muted-foreground">PC 문서나 폴더의 전체 경로를 큰따옴표로 감싸면 내용을 모델에 보냅니다. 폴더는 하위 폴더의 MD·TXT·PDF까지 포함합니다.</span>}
        </label>
        <fieldset className="flex flex-col gap-1.5">
          <legend className="mb-2 font-semibold">앱 종류 <span className="text-sm font-normal text-muted-foreground">여러 개 선택 가능</span></legend>
          <div className="flex flex-wrap gap-x-5 gap-y-2">
            {KINDS.map((k) => {
              const shut = shutOf(k)
              const Icon = k.id === 'android' ? Smartphone : k.id === 'desktop' ? Monitor : PanelsTopLeft
              return (
                <label key={k.id} className={cn('flex items-center gap-2', shut && 'text-muted-foreground')}>
                  <input type="checkbox" checked={picked.includes(k.id)} disabled={busy || !!shut}
                    onChange={(e) => setKinds((ks) => e.target.checked ? [...ks, k.id] : ks.filter((x) => x !== k.id))} />
                  <Icon aria-hidden size={23} strokeWidth={1.7} />
                  <span className="font-semibold">{k.label}</span>
                  <span className="text-sm text-muted-foreground">{shut ?? k.note}</span>
                </label>
              )
            })}
          </div>
          {picked.length > 1 && (
            <p className="text-[12px] text-muted-foreground">여러 형태는 핵심을 함께 쓰는 저장소 하나로 만들고, 풀 리퀘스트 하나에 형태마다의 README 와 배포 파일을 담는다.</p>
          )}
        </fieldset>
        <div className="flex flex-col gap-1.5">
          <span className="font-semibold">폴더</span>
          {typing ? (
            <input aria-label="비어 있는 폴더 경로" value={path} onChange={(e) => setPath(e.target.value)}
              placeholder="비어 있는 폴더 경로 — 비우면 작업 공간에 새로 만든다"
              className={`${field} h-9 font-mono text-[12.5px]`} />
          ) : (
            <div className="flex items-center gap-2">
              <Btn onClick={() => void find()} disabled={busy}>빈 폴더 고르기</Btn>
              <span className="min-w-0 wrap-anywhere text-sm text-muted-foreground">{path || '선택하지 않으면 작업 공간에 새 폴더를 만듭니다.'}</span>
              {path && <Btn tone="ghost" onClick={() => setPath('')}>지우기</Btn>}
            </div>
          )}
        </div>
        <div id="launch-models" className="launch-models" data-open={showModels}><h2>모델 설정</h2>
        <ModelPicker value={models} busy={busy} onChange={setModels}
          legend="모델 — 실행이 멈췄을 때만 [모델 바꾸기] 로 바꿀 수 있다" /></div>
        <div className="flex justify-end">
          <Btn className="mr-auto min-[1100px]:hidden" aria-controls="launch-models" aria-expanded={showModels}
            onClick={() => setShowModels(!showModels)}>모델 설정</Btn>
          <Btn type="submit" tone="primary" disabled={busy || !sentence.trim() || !picked.length || !models.spec.model || !models.build.model}>
            {busy ? '시작하는 중…' : '원샷 시작'}<ArrowRight aria-hidden size={18} />
          </Btn>
        </div>
      </form>
    </>
  )
}

/** A run before S2: its stop, what runs, or what it asks, each in its own layout. Past the bootstrap the
 *  window opens its spec instead. */
export function Body({ run, busy, act, fault }: { run: OneshotRun; busy: boolean; act: Act; fault: string }) {
  if (run.deleting) return <Top>삭제가 끝나지 않았습니다. [원샷 삭제]를 다시 눌러 마무리하세요.</Top>
  if (run.stopped || run.working) {
    return (
      <Top>
        <Fault text={fault} />
        {run.stopped ? <Stopped run={run} busy={busy} act={act} />
          : <p role="status" className="text-muted-foreground">{WORKING[run.working!] ?? run.working}</p>}
        {run.state === 'bootstrap' && <Steps run={run} />}
      </Top>
    )
  }
  if (run.state === 'intake' && run.intent) return <Restated run={run} busy={busy} act={act} fault={fault} />
  if (run.state === 'environment' && run.profile) return <Card run={run} busy={busy} act={act} fault={fault} />
  if (run.state === 'bootstrap') {
    return (
      <Split label="저장소 만들기" sideLabel="만들어지는 것" side={<>
        <Title><span>만들어지는 것</span></Title>
        <Facts run={run} />
      </>}>
        <Top><Fault text={fault} /><Steps run={run} /></Top>
      </Split>
    )
  }
  return <Top><Fault text={fault} /></Top>
}

function Stopped({ run, busy, act }: { run: OneshotRun; busy: boolean; act: Act }) {
  const s = run.stopped!
  return (
    <Halt title={STOP[s.reason] ?? s.reason} detail={s.detail}>
      {/* A card an earlier version stopped at `kind`: its resume opens the card again for the owner's confirm.
          A run stopped at `kinds` has no resume: the owner starts a new run. */}
      {s.reason !== 'kinds' && (
        <Btn tone="wait" className={GO} disabled={busy} onClick={() => void act(() => api.resumeOneshot(run.id))}>
          {s.reason === 'kind' ? '카드로 돌아가기' : '재개'}
        </Btn>
      )}
      {s.reason === 'github' && (
        <Btn disabled={busy} onClick={() => void act(() => api.resumeOneshot(run.id, true))}
          title="GitHub 에 이미 있는 같은 이름의 빈 저장소를 이 실행의 것으로 쓴다. 커밋이 하나라도 있으면 서버가 거절한다">
          이어 쓰기
        </Btn>
      )}
      {run.switchable && (
        <SwitchModels current={run.models} lost={run.lost} busy={busy} save={(m) => act(() => api.switchModels(run.id, m))} />
      )}
    </Halt>
  )
}

/** Where the run will land: the repository, its folder and who can see it. */
function Facts({ run, draft }: { run: OneshotRun; draft?: Record<string, string | number> }) {
  const v = draft ?? run.profile ?? {}
  const owner = String(v.github_owner || run.identity?.owner || '')
  const visibility = v.visibility === 'public' ? '공개' : v.visibility === 'private' ? '비공개' : '정하지 않음'
  return (
    <dl className="grid grid-cols-[6rem_minmax(0,1fr)] gap-x-3 gap-y-2.5">
      <dt className="text-muted-foreground">GitHub</dt><dd className="break-all font-mono text-[12.5px]">{owner}/{run.identity?.name}</dd>
      <dt className="text-muted-foreground">공개 범위</dt><dd>{visibility}</dd>
      <dt className="text-muted-foreground">로컬 폴더</dt><dd className="break-all font-mono text-[12.5px]">{run.identity?.path}</dd>
      <dt className="text-muted-foreground">첫 커밋</dt><dd>main 에 push 한다</dd>
    </dl>
  )
}

const field = 'rounded-md border border-input bg-background px-3 text-foreground max-[560px]:text-base'

/** The owner's sentence in large type beside what the agent understood of it. */
function Restated({ run, busy, act, fault }: { run: OneshotRun; busy: boolean; act: Act; fault: string }) {
  const intent = run.intent!
  const [name, setName] = useState(intent.name)
  const [edit, setEdit] = useState('')
  return (
    <Top wide>
      <Fault text={fault} />
      <div className="grid max-w-[80rem] grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)] items-start gap-12 max-[1100px]:grid-cols-1 max-[1100px]:gap-6">
        <section aria-label="내가 쓴 말" className="flex flex-col gap-3">
          <Title><span>내가 쓴 말</span></Title>
          <p className="whitespace-pre-wrap break-keep font-heading text-[22px] leading-snug text-balance max-[560px]:text-[18px]">{run.sentence}</p>
          {!!run.files?.length && <details>
            <summary className="cursor-pointer">모델에 전달한 문서와 이미지 {run.files.length}개</summary>
            <ul className="break-all text-muted-foreground">{run.files.map((f) => <li key={f.path}>{f.path}</li>)}</ul>
          </details>}
          {run.unread && <p>이전 실행에서 PC 문서를 읽지 못했습니다. PC에서 문서를 읽고 다시 확인하세요.</p>}
          {run.unread && !remote && <Btn disabled={busy} onClick={() => void act(() =>
            api.answerIntent(run.id, { confirm: false, edit: '첨부한 문서의 내용과 조건을 반영해 다시 정리해 주세요.' }))}>문서 읽고 다시 정리</Btn>}
        </section>
        <section aria-label="에이전트가 이해한 것" className="flex flex-col gap-4 rounded-xl border border-border bg-card p-6 max-[560px]:p-4">
          <Title><span>에이전트가 이해한 것</span></Title>
          <p className="whitespace-pre-wrap">{intent.restated}</p>
          <dl className="grid grid-cols-[5rem_minmax(0,1fr)] gap-x-3 gap-y-2">
            <dt className="text-muted-foreground">쓰는 사람</dt><dd>{intent.users}</dd>
            <dt className="text-muted-foreground">첫 화면</dt><dd>{intent.first_screen}</dd>
            <dt className="text-muted-foreground">형태</dt>
            <dd>{(intent.kinds ?? [intent.kind]).map(kindLabel).join(' · ')} <span className="text-muted-foreground">— 내가 고른 것</span></dd>
          </dl>
          {intent.unsupported && (
            <p className="rounded-md bg-wait/10 px-3 py-2">
              <span className="font-mono">{intent.kind}</span> 는 이 버전에서 만들 수 없다 — 지금은 웹앱과 Android 앱만. 새 실행을 시작해 형태를 골라라.
            </p>
          )}
          <label className="flex flex-col gap-1.5">
            <span className="text-muted-foreground">저장소 이름</span>
            <input value={run.picked ? run.picked.split(/[\\/]/).pop() : name} disabled={!!run.picked}
              onChange={(e) => setName(e.target.value)}
              title={run.picked ? '고른 폴더의 이름을 쓴다' : undefined}
              className={`${field} h-9 font-mono text-[12.5px]`} />
          </label>
          <textarea aria-label="고칠 곳" value={edit} onChange={(e) => setEdit(e.target.value)} rows={2}
            placeholder="틀린 곳이 있으면 여기에 적고 [고쳐 달라]" className={`${field} py-2`} />
          <div className="flex justify-end gap-2">
            <Btn className={GO} disabled={busy || !edit.trim()} onClick={() => void act(() => api.answerIntent(run.id, { confirm: false, edit }))}>고쳐 달라</Btn>
            <Btn tone="wait" className={GO} disabled={busy || !!intent.unsupported || !!run.unread}
              onClick={() => void act(() => api.answerIntent(run.id, { confirm: true, name }))}>맞다</Btn>
          </div>
        </section>
      </div>
    </Top>
  )
}

/** The machine's wiring the card's confirm also approves: the hub move `[연결]` would ask for, written at Register. */
function Wiring({ hub }: { hub?: OneshotRun['hub'] }) {
  if (!hub) return null
  if (hub.refused) {
    return <p className="whitespace-pre-wrap text-wait">이 PC의 배선을 아직 확인하지 못했다 — {hub.refused}. 확정해도 된다: 만드는 중에 다시 확인하고, 바꿔야 하면 [연결]에서 확인을 받는다</p>
  }
  if (!hub.needed) {
    return <p className="text-muted-foreground">{hub.checking ? '이 PC의 hook 배선을 확인하는 중…' : '이 PC의 hook 배선은 이미 맞다'}</p>
  }
  return (
    <div className="flex flex-col gap-2">
      <p className="text-wait">확정하면 이 PC의 배선도 아래처럼 바꾼다 — 사용자 단위 설정이라 다른 저장소에도 그대로 적용된다</p>
      <HubMove hub={hub} />
    </div>
  )
}

/** The environment card beside what confirming it makes outside: a repository, a folder, a push. */
function Card({ run, busy, act, fault }: { run: OneshotRun; busy: boolean; act: Act; fault: string }) {
  const [draft, setDraft] = useState<Record<string, string | number>>(run.profile!)
  return (
    <Top wide>
      <Fault text={fault} />
      <div className="grid max-w-[80rem] grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)] items-start gap-10 max-[1100px]:grid-cols-1 max-[1100px]:gap-6">
      <section aria-label="환경 카드" className="flex flex-col gap-5 rounded-xl border border-border bg-card p-6 max-[560px]:p-4">
      <div className="grid grid-cols-2 gap-x-6 gap-y-4 max-[560px]:grid-cols-1">
        {Object.entries(run.schema).map(([key, field]) => {
          const why = run.proposed[key]?.why
          const value = draft[key] ?? ''
          const set = (v: string) => setDraft({ ...draft, [key]: v })
          return (
            <label key={key} className="flex flex-col gap-1">
              <span className="text-muted-foreground">{LABEL[key] ?? key}{field.asked && ' — 직접 정한다'}</span>
              {field.options ? (
                <select value={String(value)} onChange={(e) => set(e.target.value)}
                  className="h-9 rounded-md border border-input bg-background px-2 font-mono text-[12.5px] text-foreground max-[560px]:text-base">
                  {value === '' && <option value="">고르기</option>}
                  {field.options.map((o) => (
                    <option key={o} value={o} disabled={!!field.enabled && !field.enabled.includes(o)}>
                      {key === 'device' && run.devices?.[o]
                        ? `${run.devices[o].label} — ${run.devices[o].width}×${run.devices[o].height}, ${run.devices[o].dpi} dpi`
                        : key === 'llm' ? LLM_LABEL[o] ?? o : o}{field.enabled && !field.enabled.includes(o) ? ' (아직 없음)' : ''}
                    </option>
                  ))}
                </select>
              ) : (
                <input type="text" value={String(value)}
                  onChange={(e) => set(e.target.value)}
                  className="h-9 rounded-md border border-input bg-background px-3 font-mono text-[12.5px] text-foreground max-[560px]:text-base" />
              )}
              {why && <span className="text-[12px] text-faint">{why}</span>}
            </label>
          )
        })}
      </div>
      {(run.errors.length > 0 || run.warnings.length > 0) && (
        <ul className="flex flex-col gap-1">
          {run.errors.map((e) => <li key={e} className="text-destructive">{e}</li>)}
          {run.warnings.map((w) => <li key={w} className="text-wait">{w}</li>)}
        </ul>
      )}
      <Wiring hub={run.hub} />
      <div className="flex justify-end gap-2">
        <Btn className={GO} disabled={busy} onClick={() => void act(() => api.saveProfile(run.id, draft, false))}
          title="저장하고 문제를 다시 확인한다">저장</Btn>
        <Btn tone="wait" className={GO} disabled={busy}
          onClick={() => void act(() => api.saveProfile(run.id, draft, true, run.hub?.needed && !run.hub.refused ? run.hub.digest : ''))}>
          {run.toolchain ? '확정' : '확정하고 만들기'}</Btn>
      </div>
      </section>
      {run.toolchain ? <Tools initial={run.toolchain} busy={busy} /> : (
        <section aria-label="확정하면 바깥에 남는 것" className="flex flex-col gap-4 rounded-xl border border-border p-6 max-[560px]:p-4">
          <Title><span>확정하면 바깥에 이렇게 남는다</span></Title>
          <Facts run={run} draft={draft} />
        </section>
      )}
      </div>
    </Top>
  )
}

/** An `android` card's toolchain: each piece found or missing, and the owner's one install action. */
function Tools({ initial, busy }: { initial: Toolchain; busy: boolean }) {
  const [tools, setTools] = useState(initial)
  const [fault, setFault] = useState('')
  const running = tools.job.state === 'running'
  useEffect(() => {
    if (!running) return
    const timer = setInterval(() => { api.toolchain().then(setTools).catch(() => {}) }, 3000)
    return () => clearInterval(timer)
  }, [running])
  const press = () => {
    setFault('')
    api.installToolchain().then(setTools).catch((err) => setFault(error(err)))
  }
  return (
    <section aria-label="Android 도구" className="flex flex-col gap-4 rounded-xl border border-border p-6 max-[560px]:p-4">
      <Title><span>Android 도구</span></Title>
      <ul className="flex flex-col gap-1.5">
        {tools.pieces.map((p) => (
          <li key={p.key} className="grid grid-cols-[1.25rem_minmax(0,1fr)] gap-x-2">
            <span aria-hidden className={p.path ? 'text-progress' : 'text-destructive'}>{p.path ? '✓' : '×'}</span>
            <span>{p.label}{p.version && <span className="text-muted-foreground"> {p.version}</span>}
              {!p.path && <span className="text-muted-foreground"> — 없음</span>}</span>
          </li>
        ))}
      </ul>
      {running && <p role="status" className="text-muted-foreground">{tools.job.step || '설치하는 중…'}</p>}
      {tools.job.state === 'failed' && <p className="text-destructive">{tools.job.error}</p>}
      <Fault text={fault} />
      {tools.missing.length > 0 && (
        <>
          <p className="text-[12.5px] text-muted-foreground">
            [도구 설치]를 누르면 JDK 17 과 Android SDK(플랫폼 도구, 에뮬레이터, 플랫폼, 빌드 도구, 시스템 이미지)를
            {' '}<span className="break-all font-mono">{tools.sdk}</span> 옆에 수 GB 내려받는다. 다른 폴더나 PATH 는
            바꾸지 않는다. 누르는 것은 Android SDK 라이선스에 동의하는 것이다.
          </p>
          <div className="flex justify-end">
            <Btn tone="wait" className={GO} disabled={busy || running} onClick={press}>{running ? '설치하는 중…' : '도구 설치'}</Btn>
          </div>
        </>
      )}
    </section>
  )
}

function Steps({ run }: { run: OneshotRun }) {
  const next = run.steps_order.find((s) => !run.steps[s])
  return (
    <ol aria-label="저장소 만들기 단계" className="flex flex-col">
      {run.steps_order.map((s) => (
        <li key={s} aria-current={s === next ? 'step' : undefined}
          className={cn('grid grid-cols-[1.5rem_minmax(0,1fr)] border-b border-border py-2.5 last:border-b-0',
            run.steps[s] ? '' : s === next ? 'font-semibold' : 'text-muted-foreground')}>
          <span aria-hidden className={run.steps[s] ? 'text-progress' : s === next ? 'text-progress' : 'text-faint'}>
            {run.steps[s] ? '✓' : s === next ? '→' : '·'}</span>
          <span>{STEP[s] ?? s}</span>
        </li>
      ))}
    </ol>
  )
}
