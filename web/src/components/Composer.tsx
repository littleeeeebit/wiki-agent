import { ArrowUp, Paperclip } from 'lucide-react'
import { request } from '@/lib/mobile'
import { dropped, picked, upload, type Attachment } from '@/lib/attachments'
import { scoped } from '@/lib/api'
import { AttachmentTray } from './AttachmentTray'
import { useImperativeHandle, useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'

type Props = {
  controls?: React.ReactNode
  busy: boolean
  cid?: string
  workPath?: string
  queueNotice?: boolean
  answerRef?: React.Ref<(answer: string) => void>
  onSend: (text: string, batches?: Attachment[]) => void
  /** Text put in the box from outside — a draft. A new object each time, so the
   *  same draft twice still lands. The person edits it before sending. */
  seed?: { text: string; batches?: Attachment[] } | null
  placeholder?: string
  disabled?: boolean
  max?: number
}

export function Composer({ controls, cid, workPath, queueNotice, answerRef, busy, onSend, seed, placeholder, disabled, max = 200 }: Props) {
  const [text, setText] = useState('')
  const [batches, setBatches] = useState<Attachment[]>([])
  const box = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    if (seed) {
      setText(seed.text)
      if (seed.batches) setBatches(seed.batches)
      box.current?.focus()
    }
  }, [seed])

  // Pasting several lines in is common. It grows with the content, up to a
  // limit — past that the composer would push the conversation off screen.
  useEffect(() => {
    const el = box.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, max)}px`
    el.style.overflowY = el.scrollHeight > max ? 'auto' : 'hidden'
  }, [text, max])

  const [loading, setLoading] = useState(false)
  const [notice, setNotice] = useState('')
  async function add(files: Promise<ReturnType<typeof picked>>) {
    if (!cid || loading || busy || disabled) return
    setLoading(true)
    setNotice('')
    try {
      const batch = await upload(cid, await files, workPath)
      setBatches(prev => [...prev, batch])
    } catch (error) {
      setNotice(String(error))
    } finally {
      setLoading(false)
    }
  }
  async function remove(id: string) {
    const url = workPath ? `/api/work/attachments/${id}?${new URLSearchParams({ path: workPath })}` : `/api/attachments/${cid}/${id}`
    setBatches(prev => prev.filter(b => b.id !== id))
    try {
      if (!(await request(url, { method: 'DELETE', headers: await scoped(url) })).ok) throw Error()
    } catch { setNotice('서버에서 삭제하지 못했습니다. 대화를 초기화하면 삭제됩니다.') }
  }

  useImperativeHandle(answerRef, () => (answer) => send(answer))

  function send(answer?: string) {
    const value = answer || text.trim() || (batches.length ? '첨부 자료를 검토해 주세요.' : '')
    if (!value || loading || busy || disabled) return
    if (cid) onSend(value, batches)
    else onSend(value)
    setBatches([])
    setNotice('')
    if (!answer) setText('')
  }

  return (
    <div className="composer-frame shrink-0 border-t border-border bg-card"
      onDragOver={cid ? e => e.preventDefault() : undefined}
      onDrop={cid ? e => { e.preventDefault(); void add(dropped(e.dataTransfer)) } : undefined}
      onPaste={cid ? e => {
        if (e.clipboardData.files.length) { e.preventDefault(); void add(Promise.resolve(picked(e.clipboardData.files))) }
      } : undefined}>
      {controls}
      <div className="composer flex flex-col">
        <div className="send-row mx-auto flex w-full max-w-3xl items-end gap-2 px-5 py-3">
          {cid && <details className="attachment-menu" onKeyDown={e => {
            if (e.key === 'Escape') e.currentTarget.open = false
          }} onBlur={e => {
            if (e.relatedTarget && !e.currentTarget.contains(e.relatedTarget)) e.currentTarget.open = false
          }}>
            <summary aria-label="첨부"><Paperclip size={21} /></summary>
            <div>{['파일', '폴더'].map((label, i) => (
                <label key={label} className="cursor-pointer rounded border px-2 py-2 text-xs whitespace-nowrap focus-within:ring-2">
                  {label}
                  <input type="file" className="sr-only" aria-label={label + ' 첨부'} multiple disabled={busy || disabled || loading}
                    {...(i ? { webkitdirectory: '' } : {})} onChange={e => {
                      const menu = e.currentTarget.closest('details')
                      if (menu) menu.open = false
                      if (e.target.files?.length) void add(Promise.resolve(picked(e.target.files)))
                      e.target.value = ''
                    }} />
                </label>
            ))}</div>
          </details>}
          <Textarea
            ref={box}
            rows={1}
            aria-label="질문 또는 지시"
            enterKeyHint="send"
            value={text}
            disabled={busy || disabled}
            placeholder={busy ? '답하는 중…' : (placeholder ?? '질문이나 지시를 입력하세요')}
            title="Enter로 보내기 · Shift+Enter로 줄바꿈"
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault()
                send()
              }
            }}
            style={{ maxHeight: max }}
            className="min-h-9 resize-none bg-background text-[13.5px]"
          />
          <Button onClick={() => send()} disabled={busy || disabled || loading || (!text.trim() && !batches.length)} className="h-9 text-[12.5px] font-normal">
            보내 {cid && <ArrowUp size={18} />}
          </Button>
        </div>
        {cid && <div className="attachment-status order-first mx-auto w-full max-w-3xl px-5">
          <AttachmentTray scope={cid} batches={batches} remove={remove} />
          <div role="status" className="text-xs">{loading ? '첨부 처리 중…' : notice || (queueNotice && batches.length > 0 ? '첨부가 있어 이 턴이 끝나면 보낸다' : '')}</div>
        </div>}
      </div>
    </div>
  )
}
