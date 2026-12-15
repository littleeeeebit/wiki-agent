import { Clock, Coins, Hash, Minus, Plus } from 'lucide-react'
import { Children, cloneElement, isValidElement, useId, useRef, type InputHTMLAttributes, type ReactNode } from 'react'

const units = [
  { name: '리서치 분', unit: '시간 (분)', Icon: Clock },
  { name: '리서치 호출', unit: '호출 (턴)', Icon: Hash },
  { name: '리서치 토큰', unit: '토큰', Icon: Coins },
]

export function Part({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="settings-part">
      <h2 className="font-heading text-[14px] font-semibold">{title}</h2>
      {children}
    </section>
  )
}

export function Row({ label, note, children }: { label: string; note?: string; children: ReactNode }) {
  const id = useId()
  const control = useRef<HTMLSpanElement>(null)
  if (label === '반복 발견 리서치 한도' && isValidElement<{ children: ReactNode }>(children)) {
    return <div role="group" aria-label={label} className="settings-row research-limits">
      <div>{label}<p className="text-[12.5px] text-faint">{note}</p></div>
      <div className="research-fields">
        {Children.map(children.props.children, (input) => {
          if (!isValidElement<InputHTMLAttributes<HTMLInputElement>>(input)) return input
          const field = units.find(({ name }) => name === input.props['aria-label'])
          return field ? <label><span><field.Icon size={14} />{field.unit}</span>{input}</label> : input
        })}
      </div>
    </div>
  }
  if (label === '라운드 상한' || label === '동시 실행') {
    // Native stepping respects the input bounds and keeps the existing change handler.
    const step = (amount: number) => {
      const input = control.current?.querySelector('input')
      if (!input || input.disabled) return
      input.stepUp(amount)
      input.dispatchEvent(new Event('input', { bubbles: true }))
    }
    return <div className="settings-row review-limit">
      <label htmlFor={id}>{label}
        {note && <span className="block text-[12.5px] text-faint">{note}</span>}
      </label>
      <span className="step-control" ref={control}>
        <button type="button" onClick={() => step(-1)}><Minus /><span className="sr-only">{label} 줄이기</span></button>
        {isValidElement<InputHTMLAttributes<HTMLInputElement>>(children) && cloneElement(children, { id })}
        <button type="button" onClick={() => step(1)}><Plus /><span className="sr-only">{label} 늘리기</span></button>
      </span>
    </div>
  }
  return (
    <label className="settings-row">
      <span className="min-w-0">
        <span className="block">{label}</span>
        {note && <span className="block text-[12.5px] text-faint">{note}</span>}
      </span>
      <span className="shrink-0">{children}</span>
    </label>
  )
}
