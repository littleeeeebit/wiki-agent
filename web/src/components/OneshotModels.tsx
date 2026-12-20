import { useEffect, useState } from 'react'
import { Btn } from '@/components/Modal'
import { Toolbar } from '@/components/Toolbar'
import { watchOptions, type Options } from '@/lib/api'
import { modelName, NO_ROLE, ROLE, type Lost, type Models, type Role } from '@/lib/oneshot'
import { cn } from '@/lib/utils'

/** The turns' own names, for "who did it" (`answering`: each role's last accepted turn). */
const DID: Record<string, string> = {
  intake: '요약', profile: '환경', spec: '명세 대화', design: '설계', split: '기능 나누기', frontend: '화면',
  build: '구현', review: '리뷰', critic: '화면 비평', brief: '브리프', watch: '영상 평가',
}

/** Which model each part of the run uses now, and which model last did each stage (plan 21a). */
export function ModelsList({ models, answering, className }: {
  models?: Partial<Models>; answering?: Record<string, Role | null>; className?: string
}) {
  if (!models) return <p title="「다음 작업」 창에서 고른 모델을 쓴다" className={cn('text-[12px] text-faint', className)}>모델을 고르기 전에 시작한 실행</p>
  // An answer adopted from an earlier version's copy names no model (`oneshot.adopted`): it is left out.
  const did = Object.entries(answering ?? {}).flatMap(([k, m]) => (DID[k] && m?.model ? [[k, m] as const] : []))
  const grid = 'grid grid-cols-[auto_auto] gap-x-2.5 gap-y-0.5'
  return (
    <div className={cn('flex flex-col gap-1 text-[12px] text-faint', className)}>
      <dl className={grid}>
        {(Object.keys(ROLE) as (keyof typeof ROLE)[]).map((k) => [
          <dt key={`${k}-t`}>{ROLE[k]}</dt>, <dd key={`${k}-d`} className="text-muted-foreground">{modelName(k, models[k])}</dd>,
        ])}
        {(models.research?.model || models.research?.effort) && [   // set only on a lost provider's card (plan 21c)
          <dt key="research-t">딥서칭</dt>,
          <dd key="research-d" className="text-muted-foreground">{modelName('research', models.research)}</dd>,
        ]}
      </dl>
      {did.length > 0 && (
        <details>
          <summary className="cursor-pointer">단계별로 한 모델</summary>
          <dl className={grid}>
            {did.map(([k, m]) => [
              <dt key={`${k}-t`}>{DID[k]}</dt>, <dd key={`${k}-d`} className="text-muted-foreground">{m.model}{m.effort ? ` · ${m.effort}` : ''}</dd>,
            ])}
          </dl>
        </details>
      )}
    </div>
  )
}

type Group = keyof Models
const HINT: Record<Group, string> = {
  spec: '요구 대화, 백엔드·화면 설계', build: '코드를 쓰는 작업 세션, PR 뒤의 수정',
  review: 'PR 전 리뷰, PR 뒤 리뷰 루프', critic: '스크린샷과 창을 보고 판정한다',
  research: '막힌 원인을 밖에서 찾는 딥서칭',
  evaluator: '자동 선택 시 명세나 구현이 Astra 6.3이면 소리와 화면을 함께 평가하고, 그 외에는 Gemini를 쓴다',
}
const NAME: Record<Group, string> = { ...ROLE, research: '딥서칭' }
const DECISION = 'gemini:gemini-decision-2'
const ROLES = Object.keys(ROLE) as Group[]
const PROVIDER: Record<string, string> = { claude: 'Claude', codex: 'Codex', agy: 'Gemini (Antigravity)', gemini: 'Gemini API' }
const GEMINI_EFFORTS = ['', 'low', 'medium', 'high'].map((id) => ({ id, label: id || 'medium (기본)', note: '' }))

/** One picker per role, on the CLIs' live model list: the start's, and a stopped run's switch (plan 21). The deep
 *  search's row shows only where its provider is the one lost (`research`, plan 21c). */
export function ModelPicker({ value, busy, legend, research = false, onChange }: {
  value: Models; busy: boolean; legend: string; research?: boolean; onChange: (models: Models) => void
}) {
  const [options, setOptions] = useState<Options | null>(null)
  useEffect(() => {
    const stop = new AbortController()
    watchOptions(setOptions, stop.signal).catch(() => setOptions(null))
    return () => stop.abort()
  }, [])
  const codex = options?.models.find((m) => m.id.startsWith('codex:') && m.is_default)
  const choices: Record<Group, Options | null> = {
    spec: options, build: options,
    research: options && { ...options, models: [
      { id: '', label: '딥서칭 설정 따름', note: '딥서칭 설정의 모델로 정한다', efforts: codex?.efforts ?? [] },
      ...options.models.filter((m) => m.id),
    ] },
    review: options && { ...options, models: [
      { id: '', label: '리뷰 설정 따름', note: '리뷰 루프 설정의 모델로 정한다', efforts: codex?.efforts ?? [] },
      ...options.models.filter((m) => m.id),
    ] },
    // Claude and Codex both read the screenshots (plan 21b); the empty choice is the critic's default.
    critic: options && { ...options, models: [
      { id: '', label: 'opus · high (기본)', note: '그림을 읽는 기본 비평 모델' },
      ...options.models.filter((m) => m.id),
    ] },
    evaluator: { ...(options ?? { projects: [], efforts: [], codex_error: '', codex_pending: false }), models: [
      { id: '', label: '자동 · Astra 6.3 또는 Gemini', note: '명세와 구현 모델에 따라 결정한다', efforts: GEMINI_EFFORTS },
      { id: 'gemini:gemini-4-hydrogen', label: 'Gemini · gemini-4-hydrogen', note: '네이티브 영상', efforts: GEMINI_EFFORTS },
      { id: DECISION, label: 'Gemini · gemini-decision-2', note: '눈·귀 선별 후 Hydrogen으로 확인', efforts: GEMINI_EFFORTS },
      ...((value.evaluator?.model.startsWith('gemini:') && ![DECISION, 'gemini:gemini-4-hydrogen'].includes(value.evaluator.model))
        ? [{ id: value.evaluator.model, label: value.evaluator.model, note: '네이티브 영상', efforts: GEMINI_EFFORTS }] : []),
      ...(options?.models.filter((m) => m.id) ?? []).map((m) => ({
        ...m, note: m.id === 'codex:gpt-6.3-astra' ? '소리와 영상 프레임을 함께 평가한다' : '영상은 프레임으로, 소리는 Gemini로 평가한다',
      })),
    ] },
  }
  return (
    <fieldset className="flex flex-col gap-1.5">
      <legend className="font-semibold">{legend}</legend>
      {(research ? [...ROLES, 'research' as const] : ROLES).map((k) => (
        <div key={k} role="group" aria-label={`${NAME[k]} 모델`} className="flex flex-wrap items-center gap-2">
          <span className="w-16 font-medium">{NAME[k]}</span>
          <Toolbar options={choices[k]} value={value[k] ?? NO_ROLE} busy={busy}
            onChange={(c) => onChange({ ...value, [k]: { model: c.model, effort: c.effort } })} />
          <span className="text-[12px] text-muted-foreground">{k === 'evaluator' && value[k]?.model === DECISION
            ? '의심 구간만 Hydrogen으로 확인합니다. 더빙 실험에서는 큰 문제 7건 중 4건을 찾아 더빙 누락을 놓칠 수 있습니다. 최소 점수 검사와 광고 제작 중 검수는 Hydrogen이 맡습니다.'
            : HINT[k]}</span>
        </div>
      ))}
    </fieldset>
  )
}

/** `[모델 바꾸기]` on a stopped run: the picker opens on the run's models, and closes once the run holds new ones.
 *  The switch never resumes; `[재개]` does. */
export function SwitchModels({ current, lost, busy, save }: {
  current?: Partial<Models>; lost?: Lost | null; busy: boolean; save: (models: Models) => Promise<unknown>
}) {
  const held = JSON.stringify(current ?? {})
  // Kept with the models it opened on: once the run holds others, the switch went through and it shows closed.
  const [draft, setDraft] = useState<{ on: string; models: Models } | null>(null)
  const open = draft?.on === held ? draft.models : null
  // The deep search's row: where its provider is the one lost, and wherever the run already holds one, so a save
  // never drops it unseen (the server keeps the models it is sent).
  const research = !!lost?.roles.includes('research') || !!(current?.research?.model || current?.research?.effort)
  // A lost provider's roles open on the model offered in its place (plan 21c); the owner still presses [바꾸기].
  const first = () => ({
    ...Object.fromEntries(ROLES.map((k) => [k, lost?.suggested[k] ?? current?.[k] ?? NO_ROLE])),
    ...(research ? { research: lost?.suggested.research ?? current?.research ?? NO_ROLE } : {}),
  }) as Models
  const gone = lost && (PROVIDER[lost.provider] ?? lost.provider)
  const other = lost?.other && (PROVIDER[lost.other] ?? lost.other)
  const note = lost && (!lost.roles.length ? `${gone} 로그인이 끊겼다. 그 제공자에서 돌던 역할은 모두 옮겼다 — [재개]`
    : Object.keys(lost.suggested).length
    ? `${gone} 로그인이 끊겼다. ${lost.roles.map((k) => NAME[k as Group] ?? k).join(', ')} 을(를) `
      + `${other} 모델로 채워 두었다 — 확인하고 [바꾸기] 한 뒤 [재개]`
    : other ? `${gone} 로그인이 끊겼다. ${other} 에는 로그인돼 있지만 모델 목록을 읽지 못해 채워 두지 못했다 — 직접 고르고 [바꾸기] 한 뒤 [재개]`
      : `${gone} 로그인이 끊겼고, 로그인된 다른 제공자가 없다 — 어느 쪽이든 로그인한 뒤 [재개]`)
  if (!open) {
    const button = (
      <Btn disabled={busy} title="멈춘 동안에만 바꾼다. 바뀐 역할의 다음 턴은 서버가 실행 기록으로 쓴 인계를 받고 시작한다"
        onClick={() => setDraft({ on: held, models: first() })}>
        모델 바꾸기
      </Btn>
    )
    return note ? (
      <div className="flex w-full flex-col items-start gap-2">
        <p role="status" className="text-[13px] text-muted-foreground">{note}</p>
        {button}
      </div>
    ) : button
  }
  const setOpen = (models: Models | null) => setDraft(models && { on: held, models })
  return (
    <div className="flex w-full flex-col gap-3 rounded-md border border-border bg-card px-4 py-3">
      {note && <p role="status" className="text-[13px] text-muted-foreground">{note}</p>}
      <ModelPicker value={open} busy={busy} onChange={setOpen} research={research}
        legend="바꿀 모델 — 이 실행에만, 바뀐 역할의 다음 턴부터" />
      <div className="flex gap-2">
        <Btn tone="primary" disabled={busy || !open.spec.model || !open.build.model} onClick={() => void save(open)}>바꾸기</Btn>
        <Btn tone="ghost" disabled={busy} onClick={() => setOpen(null)}>취소</Btn>
      </div>
    </div>
  )
}
