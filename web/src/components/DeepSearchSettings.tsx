import { useEffect, useState, type Dispatch, type ReactNode, type SetStateAction } from 'react'
import { getDeepSettings, setDeepSettings, type DeepSettings } from '@/lib/oneshot'

type Model = { id: string; label: string }
const ROLES = [
  ['deep', '원샷 딥서칭 조사 모델', '웹으로 다른 사람들의 실제 저장소를 찾는다 · 고르지 않으면 Codex Astra', 'Codex Astra'],
  ['rebut', '원샷 딥서칭 비판 모델', '이미 해 본 것과 공식 문서 수준의 답을 되돌린다 · 고르지 않으면 그 실행의 설계 모델', '설계 모델'],
] as const

/** The oneshot deep search's researcher and critic (`oneshot_research`). Saved by the window's one [저장]:
 *  `onEdited` holds the save while the form differs from what the server has. */
export function DeepSearchRows({ models, field, effortPicker, row, onEdited, onFault }: {
  models: Model[]; field: string; effortPicker: (id: string, value: string, set: (v: string) => void) => ReactNode
  row: (label: string, note: string, child: ReactNode) => ReactNode
  onEdited: Dispatch<SetStateAction<(() => Promise<void>) | null>>; onFault: (fault: string) => void
}) {
  const [deep, setDeep] = useState<DeepSettings | null>(null)
  const [saved, setSaved] = useState<DeepSettings | null>(null)
  useEffect(() => {
    getDeepSettings().then((s) => { setDeep(s); setSaved(s) }).catch((err) => onFault(String(err)))
  }, [onFault])
  const edited = !!deep && JSON.stringify(deep) !== JSON.stringify(saved)
  useEffect(() => {
    onEdited(edited && deep ? () => async () => { const s = await setDeepSettings(deep); setDeep(s); setSaved(s) } : null)
  }, [edited, deep, onEdited])
  if (!deep) return null
  return <section className="deep-settings"><h3>원샷 딥서칭</h3>{ROLES.map(([key, label, note, none]) => {
    const model = deep[`${key}_model`]
    return <div key={key}>{row(label.replace('원샷 딥서칭 ', ''), note, (
      <span className="flex gap-1.5">
        <select value={model} aria-label={label} className={`${field} w-32 font-sans`}
          onChange={(e) => setDeep({ ...deep, [`${key}_model`]: e.target.value, [`${key}_effort`]: '' })}>
          <option value="">{none}</option>
          {model && !models.some((m) => m.id === model) && <option value={model}>{model}</option>}
          {models.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
        </select>
        {model && effortPicker(model, deep[`${key}_effort`], (v) => setDeep({ ...deep, [`${key}_effort`]: v }))}
      </span>))}</div>
  })}</section>
}
