import { Popover } from '@base-ui/react/popover'
import { ArrowDownToLine, ArrowUp, ChevronDown, Paperclip, Pause, X } from 'lucide-react'
import { useCallback, useImperativeHandle, useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'

type Props = {
  draftKey?: string
  selector?: React.ReactNode
  model?: string
  scope?: React.ReactNode
  controls?: React.ReactNode
  follow: boolean
  setFollow: (enabled: boolean) => void
  busy: boolean
  answerRef?: React.Ref<(answer: string) => void>
  onSend: (text: string) => void
  /** Text put in the box from outside — a draft. A new object each time, so the
   *  same draft twice still lands. The person edits it before sending. */
  seed?: { text: string } | null
  placeholder?: string
  disabled?: boolean
  max?: number
}

// Window-local only. Switching a pane never persists text or paths to disk.
const drafts = new Map<string, string>()
const consumed = new WeakSet<object>()
const prefix = '참고 경로 · '

export function Composer({ draftKey, model, selector, scope, controls, follow, setFollow, answerRef, busy, onSend, seed, placeholder, disabled, max = 200 }: Props) {
  const [text, update] = useState(() => draftKey && drafts.get(draftKey) || '')
  const [path, setPath] = useState('')
  const [adding, setAdding] = useState(false)
  const lines = text.split('\n')
  const setText = useCallback((value: string) => {
    if (draftKey) {
      if (value) drafts.set(draftKey, value)
      else drafts.delete(draftKey)
    }
    update(value)
  }, [draftKey])
  function insert() {
    if (!path.trim()) return
    setText([text, prefix + path.trim()].filter(Boolean).join('\n'))
    setPath('')
    setAdding(false)
    box.current?.focus()
  }
  const box = useRef<HTMLTextAreaElement>(null)

  useEffect(() => {
    if (seed && !consumed.has(seed)) {
      consumed.add(seed)
      setText(seed.text)
      box.current?.focus()
    }
  }, [seed, setText])

  // Pasting several lines in is common. It grows with the content, up to a
  // limit — past that the composer would push the conversation off screen.
  useEffect(() => {
    const el = box.current
    if (!el) return
    el.style.height = 'auto'
    if (text) el.style.height = `${Math.min(el.scrollHeight, max)}px`
    el.style.overflowY = el.scrollHeight > max ? 'auto' : 'hidden'
  }, [text, max])

  useImperativeHandle(answerRef, () => (answer) => send(answer))

  function send(answer?: string) {
    const value = answer || text.trim()
    if (!value || busy || disabled) return
    onSend(value)
    if (!answer) setText('')
  }

  return (
    <div className="composer-frame shrink-0 border-t border-border bg-card">
      <div className="composer-controls">
        {scope}
        <label className="auto-scroll" title={follow ? '자동 스크롤 끄기' : '최신 내용으로 이동하고 자동 스크롤 켜기'}>
          <input type="checkbox" aria-label="자동 스크롤" checked={follow} onChange={e => setFollow(e.target.checked)} />
          {follow ? <ArrowDownToLine aria-hidden size={17} /> : <Pause aria-hidden size={17} />}
          <span>자동 스크롤</span>
        </label>
        {controls}
      </div>
      {draftKey && lines.map((line, i) => line.startsWith(prefix) && <div key={i} className="path-chip">
        <span>{line.slice(prefix.length)}</span>
        <button aria-label="경로 제거" onClick={() => setText(lines.filter((_, n) => n !== i).join('\n'))}><X size={16} /></button>
      </div>)}
      <div className="composer flex flex-col">
        <div className="send-row mx-auto flex w-full max-w-3xl items-end gap-2 px-5 py-3">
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
          {draftKey && <Popover.Root open={adding} onOpenChange={setAdding}>
            <Popover.Trigger aria-label="PC 경로 첨부" title="PC 경로 첨부" className="path-trigger"><Paperclip size={18} /></Popover.Trigger>
            <Popover.Portal><Popover.Positioner positionMethod="fixed" side="top" align="start" sideOffset={8} className="z-40">
              <Popover.Popup className="compose-pop">
                <Popover.Title>PC 경로 첨부</Popover.Title>
                <Popover.Description>휴대폰에서도 연결된 PC에서 읽을 수 있는 파일 경로를 입력하세요. 메시지에 경로만 추가합니다.</Popover.Description>
                <input aria-label="파일 경로" value={path} onChange={e => setPath(e.target.value)}
                  onKeyDown={e => { if (e.key === 'Enter' && !e.nativeEvent.isComposing) insert() }} />
                <Button disabled={!path.trim()} onClick={insert}>경로 추가</Button>
              </Popover.Popup>
            </Popover.Positioner></Popover.Portal>
          </Popover.Root>}
          {selector && <Popover.Root>
            <Popover.Trigger className="model-trigger" title={model}><span>{model || '모델 선택'}</span><ChevronDown size={15} /></Popover.Trigger>
            <Popover.Portal><Popover.Positioner positionMethod="fixed" side="top" align="end" sideOffset={8} className="z-40">
              <Popover.Popup className="compose-pop">
                <Popover.Title>모델과 추론 강도</Popover.Title>
                {selector}
              </Popover.Popup>
            </Popover.Positioner></Popover.Portal>
          </Popover.Root>}
          <Button onClick={() => send()} disabled={busy || disabled || !text.trim()} className="h-9 text-[12.5px] font-normal">
            보내 <ArrowUp size={18} />
          </Button>
        </div>
      </div>
    </div>
  )
}
