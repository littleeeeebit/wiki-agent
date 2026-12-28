import { useRef, useState } from 'react'
import { ListChecks, MapPin, Trash2 } from 'lucide-react'
import { Btn, Modal } from '@/components/Modal'
import { letter, type Act, type Item } from '@/components/UiCandidates'
import type { Screen } from '@/components/UiImprove'
import { Textarea } from '@/components/ui/textarea'
import { editsOf, partLabel, type Draft, type Edit } from '@/lib/uiLive'

export function EditQueue({ draft, stale, update, item, items, screens, working, editable, stopped, act, locate, t }: {
  draft?: Draft; stale: boolean; update: (edits: Edit[], linked?: boolean) => void; item: Item; items: Item[]; screens: Screen[]
  working: boolean; editable: boolean; stopped: boolean; act: Act; locate: (edit: Edit) => void; t: (s: string) => string
}) {
  const [open, setOpen] = useState(false)
  const [failed, setFailed] = useState(false)
  const sending = useRef(false)
  const last = item.rounds?.at(-1)?.request
  const targets = draft?.targets ?? editsOf(last ?? undefined)
  if (!targets.length) return null
  const pending = !!draft && !editable && item.request?.batch_id === draft.batch_id
  const busy = working || pending
  const touched = new Set(targets.map(e => e.screen))
  const responsive = screens.some(s => touched.has(s.name) && !s.size)
  const related = screens.some(s => s.state_of && touched.has(s.state_of) && !touched.has(s.name) && item.mockups?.[s.name])
  const missing = ({ take, screen }: Edit) => !!draft && take && !items.some(i => i.id === take.source &&
    i.rounds?.at(-1)?.n === take.round && i.state === 'done' && !i.variants && i.mockups?.[screen])
  const invalid = stale || targets.some(e => missing(e) || !e.take && !e.note.trim())
  const send = async () => {
    if (!draft || sending.current || busy || invalid || !editable) return
    sending.current = true
    try {
      const ok = await act(`${item.id}/revise`, { ...draft, linked: related && draft.linked, screen: targets[0].screen, scope: 'current' })
      setFailed(!ok)
      if (ok) setOpen(false)
    } finally { sending.current = false }
  }
  return <>
    <Btn tone={draft ? 'plain' : 'ghost'} className="h-8 tabular-nums" onClick={() => { setFailed(false); setOpen(true) }} aria-haspopup="dialog">
      <ListChecks size={15} />{!draft ? `수정 ${targets.length}건 보기` : `${pending && !stopped ? '수정 중' : '예약'} ${targets.length}건`}</Btn>
    {open && <Modal wide title={`후보 ${letter(item.id)} · ${draft ? '수정 예약' : '수정 내역'}`} onClose={() => setOpen(false)} locked={working}
      foot={draft && !pending && <>
        <Btn tone="ghost" disabled={working} onClick={() => setOpen(false)}>계속 둘러보기</Btn>
        <Btn tone="primary" className="h-8" disabled={busy || invalid || !editable} onClick={() => void send()}>
          {targets.length > 1 ? `${targets.length}건 일괄 수정` : '예약한 1건 수정'}</Btn>
      </>}>
      <p className="mb-3 break-keep text-sm text-muted-foreground">
        {!draft ? '위치를 누르면 수정한 화면으로 이동합니다.'
          : stale ? '후보가 바뀌었습니다. 메모를 복사한 뒤 이전 예약을 빼고 다시 선택하세요.'
          : pending && stopped ? '수정이 멈췄습니다. 상단에서 다시 시작할 수 있습니다.'
          : pending ? '요청을 보냈습니다. 새 회차가 저장되면 목록이 비워집니다.'
          : responsive ? '같은 문제는 PC와 휴대폰에서 함께 고칩니다. 한쪽만 바꾸려면 메모에 적어 주세요.'
          : `${draft.round}회차 기준 · 위치를 누르면 해당 화면으로 이동합니다.`}
      </p>
      {draft && related && !pending && <label className="mb-4 flex cursor-pointer items-start gap-2 text-sm">
        <input type="checkbox" className="mt-0.5 size-4 shrink-0" checked={draft.linked} disabled={busy || stale}
          onChange={e => update(targets, e.target.checked)} />
        <span>같은 화면의 세부 상태에도 공통 변경 반영
          <span className="block text-[13px] text-muted-foreground">추가 검토로 시간과 토큰이 더 듭니다.</span></span></label>}
      <ol className="space-y-4">{targets.map((e, n) =>
        <li key={n} className="space-y-1.5">
          <div className="flex items-center gap-1">
            <button type="button" className="flex min-w-0 flex-1 items-start gap-2 rounded-md py-1 text-left hover:bg-secondary"
              disabled={stale || busy} onClick={() => { setOpen(false); locate(e) }}>
              <MapPin size={15} className="mt-0.5 shrink-0 text-primary" />
              <span className="min-w-0 [overflow-wrap:anywhere]">
                <span className="block text-[13px] text-muted-foreground">{t(e.screen)} · {e.width ? `${e.width}px` : '창 맞춤'}에서 선택</span>
                <span className="text-[15px] font-medium">{partLabel(e)}</span>
                {e.take && <span className="block">← 후보 {letter(e.take.source)} · {e.take.part}</span>}
              </span>
            </button>
            {draft && !pending && <Btn tone="ghost" className="size-9 justify-center p-0 hover:text-destructive" disabled={busy}
              title="예약에서 빼기" aria-label={`예약 ${n + 1} 빼기`} onClick={() => update(targets.filter(x => x !== e))}>
              <Trash2 size={16} /></Btn>}
          </div>
          {!draft || pending ? e.note && <p className="whitespace-pre-wrap pl-6 text-sm [overflow-wrap:anywhere]">{e.note}</p>
            : <Textarea rows={2} aria-label={`예약 ${n + 1} 수정 내용`} value={e.note} maxLength={1500}
            className="max-h-36 resize-none bg-background text-sm" readOnly={stale || busy}
            placeholder={e.take ? '추가로 바꿀 점 (선택)' : '수정할 내용을 입력하세요'}
            onChange={event => update(targets.map(x => x === e ? { ...x, note: event.target.value } : x))} />}
          {missing(e) && <p role="alert" className="text-destructive">원본 후보가 바뀌었습니다. 이 예약을 빼고 원본을 다시 선택하세요.</p>}
        </li>)}</ol>
      {!draft && !!last?.inherited?.length && <p className="mt-4 text-sm">함께 수정한 세부 상태 · {last.inherited.map(t).join(', ')}</p>}
      {!draft && !!last?.conflicts?.length && <p className="mt-3 text-sm text-wait">구조가 달라 원본을 유지한 상태 · {last.conflicts.map(t).join(', ')}</p>}
      {failed && <p role="alert" className="mt-3 text-destructive">요청을 보내지 못했습니다. 예약은 그대로 남아 있습니다.</p>}
    </Modal>}
  </>
}
