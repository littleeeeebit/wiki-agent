import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { X } from 'lucide-react'
import type { Keep, Kept } from '@/lib/api'
import { Layer } from '@/lib/layer'
import { cn } from '@/lib/utils'

/** Every modal of the window, on the platform's `<dialog>`: it traps focus,
 *  closes on Escape and draws its own backdrop. A click on the backdrop
 *  closes it too. */
export function Modal({ title, onClose, children, foot, wide, locked }: {
  title: string
  onClose: () => void
  children: ReactNode
  /** The buttons, right-aligned under the body. */
  foot?: ReactNode
  wide?: boolean
  /** Not closable — by Escape, the backdrop or ✕ — while what it started runs. */
  locked?: boolean
}) {
  const box = useRef<HTMLDialogElement>(null)
  const [layer, setLayer] = useState<HTMLDialogElement | null>(null)
  const pressed = useRef(false)
  const outside = (e: { target: EventTarget; clientX: number; clientY: number }) => {
    const r = box.current?.getBoundingClientRect()
    return !!r && e.target === box.current &&
      (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom)
  }
  // Opened once; unmounting removes it. Closing it in a cleanup would fire
  // `close`, and so `onClose`, on StrictMode's rehearsal unmount.
  useEffect(() => {
    if (box.current && !box.current.open) box.current.showModal()
  }, [])
  return (
    <Layer.Provider value={layer}>
    <dialog
      ref={(el) => { box.current = el; setLayer(el) }}
      aria-label={title}
      onClose={onClose}
      // Escape closes a `<dialog>` by itself; the component stayed mounted
      // and its request's answer landed on a screen that had moved on.
      onCancel={(e) => locked && e.preventDefault()}
      // The backdrop is outside the box. A click's target is what holds both its press and its release:
      // a list that opens on the press over its trigger made a press inside read as the backdrop.
      onPointerDown={(e) => { pressed.current = outside(e) }}
      onClick={(e) => pressed.current && outside(e) && !locked && onClose()}
      className={cn('m-auto max-h-[85dvh] max-w-[calc(100vw-2rem)] rounded-[var(--ui-radius-md)] border border-border bg-card p-0 text-foreground',
        'backdrop:bg-black/50', wide ? 'w-[40rem]' : 'w-[28rem]')}
    >
      <div className="flex max-h-[85dvh] flex-col">
        <div className="flex h-12 shrink-0 items-center justify-between border-b border-border px-4">
          <h2 className="font-heading text-[18px] font-semibold">{title}</h2>
          <button type="button" onClick={onClose} aria-label="닫기" disabled={locked}
            className="grid size-7 place-items-center rounded-md text-muted-foreground hover:bg-secondary disabled:opacity-40">
            <X className="size-4" />
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4 text-[12.5px]">{children}</div>
        {foot && <div className="flex shrink-0 justify-end gap-2 border-t border-border px-4 py-3">{foot}</div>}
      </div>
    </dialog>
    </Layer.Provider>
  )
}

/** A clear's question: what becomes of the conversation. `onClose` gets the
 *  line to show after — empty when nothing was done. */
export function ClearAsk({ onClear, onClose }: {
  onClear: (keep: Keep) => Promise<Kept>
  onClose: (said: string) => void
}) {
  const [working, setWorking] = useState<Keep | ''>('')
  const [fault, setFault] = useState('')
  const pick = async (keep: Keep) => {
    setFault('')
    setWorking(keep)
    try {
      const kept = await onClear(keep)
      onClose(keep === 'delete' ? '대화를 지웠다.'
        : kept.fault ?? (kept.memory ? `메모리로 남겼다 — ${kept.memory} · 원시 대화 ${kept.raw}` : '남길 대화가 없었다.'))
    } catch (err) {
      setFault(String(err instanceof Error ? err.message : err))
      setWorking('')
    }
  }
  return (
    <Modal title="문맥 비우기" locked={!!working} onClose={() => onClose('')} foot={(
      <>
        <Btn disabled={!!working} onClick={() => onClose('')}>취소</Btn>
        <Btn tone="danger" disabled={!!working} onClick={() => void pick('delete')}>
          {working === 'delete' ? '지우는 중…' : '지우기'}
        </Btn>
        <Btn tone="primary" disabled={!!working} onClick={() => void pick('memory')}
          title="원시 대화와 정리한 메모리를 .wiki/memory/ 에 쓴다 · 정리에 모델 한 턴">
          {working === 'memory' ? '정리하는 중…' : '메모리로 남기기'}
        </Btn>
      </>
    )}>
      <p>지금까지의 대화를 어떻게 할까? 지우기는 되돌릴 수 없다.</p>
      {fault && <p role="alert" className="mt-2 whitespace-pre-wrap text-destructive">{fault}</p>}
    </Modal>
  )
}

/** A picture enlarged in its own modal dialog: Escape, the backdrop or [닫기] close only it, and the
 *  focus goes back to whatever opened it. React passes a dialog's `close` and `cancel` up its tree,
 *  so they stop here before an enclosing window's own close. */
export function Zoom({ src, alt = '', close }: { src: string; alt?: string; close: () => void }) {
  const box = useRef<HTMLDialogElement>(null)
  const opener = useRef<Element | null>(null)
  useEffect(() => {
    if (!box.current || box.current.open) return
    opener.current = document.activeElement
    box.current.showModal()
  }, [])
  return (
    <dialog ref={box} aria-label={alt || '화면 사진'} onCancel={(e) => e.stopPropagation()}
      onClose={(e) => { e.stopPropagation(); close(); (opener.current as HTMLElement | null)?.focus() }}
      onClick={(e) => { e.stopPropagation(); if (e.target === box.current) box.current.close() }}
      className="m-auto max-h-[95dvh] max-w-[95vw] bg-transparent p-0 backdrop:bg-black/70">
      <div className="flex flex-col items-end gap-2">
        <Btn autoFocus onClick={() => box.current?.close()}>닫기</Btn>
        <img src={src} alt={alt} className="max-h-[85dvh] max-w-full" />
      </div>
    </dialog>
  )
}

/** The window's buttons: one height (28px), three weights. `primary` is the
 *  one action a modal or card exists for; `wait` answers a person-waiting
 *  write; everything else is plain. */
export function Btn({ tone = 'plain', className, ...props }:
  React.ButtonHTMLAttributes<HTMLButtonElement> & { tone?: 'plain' | 'primary' | 'wait' | 'danger' | 'ghost' }) {
  return (
    <button
      type="button"
      {...props}
      className={cn('inline-flex h-7 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md px-2.5 text-[12.5px] disabled:opacity-40',
        tone === 'plain' && 'border border-border bg-background hover:bg-secondary',
        tone === 'primary' && 'bg-primary text-primary-foreground hover:brightness-105',
        tone === 'wait' && 'bg-wait text-wait-foreground hover:brightness-105',
        tone === 'danger' && 'border border-destructive/40 text-destructive hover:bg-destructive/10',
        tone === 'ghost' && 'text-muted-foreground hover:bg-secondary hover:text-foreground',
        className)}
    />
  )
}
