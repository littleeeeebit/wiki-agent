import { useState, type ReactNode } from 'react'
import { Btn } from '@/components/Modal'
import { Toolbar, type Choice } from '@/components/Toolbar'
import type { Run } from '@/components/UiImprove'
import type { Options } from '@/lib/api'

export type Roles = { main: Choice; fast?: Choice }
const EMPTY = { model: '', effort: '' }
const INHERIT = { id: '', label: '메인 모델 사용', note: '메인 모델과 같은 모델로 실행' }

function modelLabel(model: string, effort?: string) {
  return effort ? `${model} (${effort})` : model
}

export function ModelMeta({ run }: { run: Run }) {
  if (run.state === 'running' && run.live?.model)
    return `${run.live.slot === 'fast' ? '보조' : '메인'} · ${modelLabel(run.live.model, run.live.effort)}`
  const main = run.roles?.main ?? run.role
  const fast = run.roles?.fast
  if (!main?.model) return ''
  const distinct = fast?.model && (fast.model !== main.model || (fast.effort || '') !== (main.effort || ''))
  return `메인 ${modelLabel(main.model, main.effort)}` + (distinct ? ` · 보조 ${modelLabel(fast.model, fast.effort)}` : '')
}

type Props = {
  run?: Run
  options: Options | null
  busy: boolean
  onSave: (roles: Roles) => Promise<boolean>
}

export function UiRoles({ run, options, busy, onSave, onCancel, children, submit }: Props & {
  submit: string; onCancel?: () => void; children?: ReactNode
}) {
  const [main, setMain] = useState(run?.roles?.main ?? run?.role ?? EMPTY)
  const [fast, setFast] = useState(run?.roles?.fast ?? EMPTY)
  const secondary = options && { ...options, models: [INHERIT, ...options.models.filter(m => m.id && m.supports_images !== false)] }
  return <div className="diagnosis-card survey-models w-full">
    <section className="grid w-full min-w-0 gap-5 @3xl:grid-cols-2">
      <fieldset className="min-w-0">
        <legend className="survey-role font-semibold">메인 모델</legend>
        <p className="mb-2 mt-1 text-sm text-muted-foreground">화면 목록 발굴 · 비평 · 컨셉 · 대표 화면 설계</p>
        <Toolbar value={main} options={options} busy={busy} onChange={setMain} />
      </fieldset>
      <fieldset className="min-w-0">
        <legend className="survey-role font-semibold">보조 모델</legend>
        <p className="mb-2 mt-1 text-sm text-muted-foreground">나머지 화면 전개 · 자동 보정 · 빠른 수정</p>
        <Toolbar value={fast} options={secondary} busy={busy} effortLocked={!fast.model}
          onChange={next => setFast(next.model ? next : EMPTY)} />
      </fieldset>
    </section>
    {children}
    <Btn tone="primary" disabled={busy || !main.model}
      onClick={() => void onSave(fast.model ? { main, fast } : { main })}>{submit}</Btn>
    {onCancel && <Btn tone="ghost" disabled={busy} onClick={onCancel}>취소</Btn>}
  </div>
}
