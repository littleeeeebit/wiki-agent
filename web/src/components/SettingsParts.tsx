import { Minus, Plus } from 'lucide-react'
import { cloneElement, isValidElement, useId, useRef, type InputHTMLAttributes, type ReactNode } from 'react'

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
