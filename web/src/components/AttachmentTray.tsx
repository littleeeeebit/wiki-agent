import { useEffect, useState } from 'react'
import { get } from '@/lib/api'
import { picked, upload, type Attachment } from '@/lib/attachments'

export function SpecUpload({ id, working, act }: {
  id: string; working: string; act: (label: string, upload: () => Promise<unknown>) => Promise<void>
}) {
  return <label className="mt-2 inline-block cursor-pointer rounded border px-2 py-1 text-xs focus-within:ring-2">
    {working === 'attachment' ? '첨부 처리 중…' : '명세에 파일 추가'}
    <input type="file" multiple className="sr-only" disabled={!!working} onChange={e => {
      const files = e.currentTarget.files ? picked(e.currentTarget.files) : []
      e.currentTarget.value = ''
      if (files.length) void act('attachment', () => upload(`spec-${id}`, files))
    }} />
  </label>
}

function Preview({ url }: { url: string }) {
  const [src, setSrc] = useState('')
  useEffect(() => {
    let source = '', active = true
    void get(url).then(r => r.ok ? r.blob() : null).then(blob => {
      if (active && blob) setSrc(source = URL.createObjectURL(blob))
    }).catch(() => {})
    return () => { active = false; URL.revokeObjectURL(source) }
  }, [url])
  return src ? <img src={src} alt="" className="size-10 rounded object-cover" /> : null
}

const labels: Record<string, string> = { document: '문서', pdf: 'PDF', audio: '오디오', image: '이미지', video: '동영상' }

export function AttachmentTray({ batches, scope, remove }: {
  batches?: Attachment[]; scope: string; remove?: (id: string) => void
}) {
  if (!batches?.length) return null
  return <div aria-label="첨부 자료" className="mx-auto flex max-h-44 max-w-3xl flex-wrap gap-2 overflow-auto py-2 text-xs">
    {batches.map(({ id, items, skipped }) => {
      const groups = new Map<string, typeof items>()
      for (const item of items) {
        const key = item.path.split('/')[0]
        if (!groups.has(key)) groups.set(key, [])
        groups.get(key)!.push(item)
      }
      return <div key={id} className="flex min-w-0 items-start gap-2 rounded-md border bg-background p-2">
        <div className="min-w-0 space-y-1 break-all">
          {[...groups].map(([name, rows]) => {
            const files = rows.map(item => <div key={item.path} className="flex items-center gap-2">
              {item.images[0] && <Preview url={scope === 'work' && item.preview || `/api/attachment-preview/${scope}/${id}/${item.images[0]}`} />}
              <span className="rounded bg-secondary px-1">{labels[item.kind]}</span>
              <span>{item.path} · {Math.ceil(item.size / 1000)} KB {item.notice && <strong>{item.notice}</strong>}</span>
            </div>)
            return rows[0].path.includes('/') ? <details key={name}>
              <summary className="cursor-pointer">폴더 {name} · {rows.length}개 · {Math.ceil(rows.reduce((n, i) => n + i.size, 0) / 1000)} KB</summary>
              {files}</details> : files
          })}
          {!!skipped && <p>비공개 또는 제외 파일 {skipped}개 건너뜀</p>}
        </div>
        {remove && <button type="button" aria-label="첨부 묶음 제거" onClick={() => remove(id)}>×</button>}
      </div>
    })}
  </div>
}
