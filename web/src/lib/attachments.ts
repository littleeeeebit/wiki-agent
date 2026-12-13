import { request } from '@/lib/mobile'
import { json, scoped } from './api'

export type Attachment = {
  id: string
  skipped: number
  items: { path: string; size: number; kind: string; images: string[]; preview?: string; notice?: string }[]
}
type Pick = { file: File; path: string }

function allowed(path: string) {
  return path.split('/').every(part => part && !/^(?:\.\.|\.git|\.claude|\.codex|\.gemini|\.agents|\.sandbox-secrets|node_modules|\.venv|__pycache__|dist|target|auth\.json|credentials\.json|sandbox_users\.json|id_rsa|id_ed25519)$/i.test(part)
    && !/\.(pem|key|p12|pfx)$/i.test(part) && (!/^\.env/i.test(part) || /\.(example|sample|template)$/i.test(part)))
}

export function picked(files: FileList) {
  return Array.from(files, file => ({ file, path: file.webkitRelativePath || file.name }))
}

export async function dropped(transfer: DataTransfer) {
  const entries = Array.from(transfer.items, item => item.webkitGetAsEntry?.()).filter(Boolean)
  if (!entries.length) return picked(transfer.files)
  const result: Pick[] = []
  async function visit(entry: FileSystemEntry) {
    if (entry.isFile) {
      const file = await new Promise<File>((ok, fail) => (entry as FileSystemFileEntry).file(ok, fail))
      result.push({ file, path: entry.fullPath.slice(1) })
      if (result.length > 100) throw Error('한 번에 100개까지 선택하세요.')
    } else {
      const reader = (entry as FileSystemDirectoryEntry).createReader()
      for (;;) {
        const group = await new Promise<FileSystemEntry[]>((ok, fail) => reader.readEntries(ok, fail))
        if (!group.length) return
        for (const child of group) await visit(child)
      }
    }
  }
  for (const entry of entries) if (entry) await visit(entry)
  return result
}

export async function upload(cid: string, picks: Pick[], workPath?: string) {
  const url = workPath ? '/api/work/attachments' : cid.startsWith('spec-')
    ? '/api/specs/' + cid.slice(5) + '/attachments' : '/api/attachments/' + cid
  const body = new FormData()
  if (workPath) body.append('path', workPath)
  const files = picks.filter(p => allowed(p.path))
  if (!files.length) throw Error('첨부할 파일이 없습니다. 비공개 파일과 제외 폴더는 건너뜁니다.')
  if (files.length > 100 || files.reduce((n, p) => n + p.file.size, 0) > 32_000_000)
    throw Error('한 번에 100개, 32 MB까지 첨부할 수 있습니다.')
  for (const { file, path } of files) {
    body.append('files', file, file.name)
    body.append('paths', path)
  }
  body.append('excluded', String(picks.length - files.length))
  const batch = await json<Attachment>(await request(url, { method: 'POST', headers: await scoped(url), body }), '첨부')
  if (!batch.items.length) throw Error('모든 파일이 제외되었습니다.')
  return batch
}
