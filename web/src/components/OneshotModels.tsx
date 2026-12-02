import { useEffect, useState } from 'react'
import { Btn } from '@/components/Modal'
import { Toolbar } from '@/components/Toolbar'
import { watchOptions, type Options } from '@/lib/api'
import { modelName, NO_ROLE, ROLE, type Models, type Role } from '@/lib/oneshot'
import { cn } from '@/lib/utils'

/** The turns' own names, for "who did it" (`answering`: each role's last accepted turn). */
const DID: Record<string, string> = {
  intake: '요약', profile: '환경', spec: '명세 대화', design: '설계', split: '기능 나누기', frontend: '화면',
  build: '구현', review: '리뷰', critic: '화면 비평', brief: '브리프',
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
        {(Object.keys(ROLE) as (keyof Models)[]).map((k) => [
          <dt key={`${k}-t`}>{ROLE[k]}</dt>, <dd key={`${k}-d`} className="text-muted-foreground">{modelName(k, models[k])}</dd>,
        ])}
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

const HINT: Record<keyof Models, string> = {
  spec: '요구 대화, 백엔드·화면 설계', build: '코드를 쓰는 작업 세션, PR 뒤의 수정',
  review: 'PR 전 리뷰, PR 뒤 리뷰 루프', critic: '스크린샷과 창을 보고 판정한다',
}
const ROLES = Object.keys(ROLE) as (keyof Models)[]

/** One picker per role, on the CLIs' live model list: the start's, and a stopped run's switch (plan 21). */
export function ModelPicker({ value, busy, legend, onChange }: {
  value: Models; busy: boolean; legend: string; onChange: (models: Models) => void
}) {
  const [options, setOptions] = useState<Options | null>(null)
  useEffect(() => {
    const stop = new AbortController()
    watchOptions(setOptions, stop.signal).catch(() => setOptions(null))
    return () => stop.abort()
  }, [])
  const codex = options?.models.find((m) => m.id.startsWith('codex:') && m.is_default)
  const choices: Record<keyof Models, Options | null> = {
    spec: options, build: options,
    review: options && { ...options, models: [
      { id: '', label: '리뷰 설정 따름', note: '리뷰 루프 설정의 모델로 정한다', efforts: codex?.efforts ?? [] },
      ...options.models.filter((m) => m.id),
    ] },
    // A Codex session cannot carry the screenshots yet (plan 21b): Claude's models only.
    critic: options && { ...options, models: [
      { id: '', label: 'opus · high (기본)', note: '그림을 읽는 기본 비평 모델' },
      ...options.models.filter((m) => m.id && !m.id.startsWith('codex:')),
    ] },
  }
  return (
    <fieldset className="flex flex-col gap-1.5">
      <legend className="font-semibold">{legend}</legend>
      {ROLES.map((k) => (
        <div key={k} role="group" aria-label={`${ROLE[k]} 모델`} className="flex flex-wrap items-center gap-2">
          <span className="w-16 font-medium">{ROLE[k]}</span>
          <Toolbar options={choices[k]} value={value[k]} busy={busy}
            onChange={(c) => onChange({ ...value, [k]: { model: c.model, effort: c.effort } })} />
          <span className="text-[12px] text-muted-foreground">{HINT[k]}</span>
        </div>
      ))}
    </fieldset>
  )
}

/** `[모델 바꾸기]` on a stopped run: the picker opens on the run's models, and closes once the run holds new ones.
 *  The switch never resumes; `[재개]` does. */
export function SwitchModels({ current, busy, save }: {
  current?: Partial<Models>; busy: boolean; save: (models: Models) => Promise<unknown>
}) {
  const held = JSON.stringify(current ?? {})
  // Kept with the models it opened on: once the run holds others, the switch went through and it shows closed.
  const [draft, setDraft] = useState<{ on: string; models: Models } | null>(null)
  const open = draft?.on === held ? draft.models : null
  if (!open) {
    return (
      <Btn disabled={busy} title="멈춘 동안에만 바꾼다. 바뀐 역할의 다음 턴은 서버가 실행 기록으로 쓴 인계를 받고 시작한다"
        onClick={() => setDraft({ on: held, models: Object.fromEntries(ROLES.map((k) => [k, current?.[k] ?? NO_ROLE])) as Models })}>
        모델 바꾸기
      </Btn>
    )
  }
  const setOpen = (models: Models | null) => setDraft(models && { on: held, models })
  return (
    <div className="flex w-full flex-col gap-3 rounded-md border border-border bg-card px-4 py-3">
      <ModelPicker value={open} busy={busy} onChange={setOpen}
        legend="바꿀 모델 — 이 실행에만, 바뀐 역할의 다음 턴부터" />
      <div className="flex gap-2">
        <Btn tone="primary" disabled={busy} onClick={() => void save(open)}>바꾸기</Btn>
        <Btn tone="ghost" disabled={busy} onClick={() => setOpen(null)}>취소</Btn>
      </div>
    </div>
  )
}
