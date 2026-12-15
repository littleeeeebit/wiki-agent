import type { ReactNode } from 'react'

export function Part({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="settings-part">
      <h2 className="font-heading text-[14px] font-semibold">{title}</h2>
      {children}
    </section>
  )
}

export function Row({ label, note, children }: { label: string; note?: string; children: ReactNode }) {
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
