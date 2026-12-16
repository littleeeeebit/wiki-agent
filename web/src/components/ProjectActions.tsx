import { useState } from 'react'
import { Btn } from '@/components/Modal'
import * as api from '@/lib/api'
import { remote } from '@/lib/mobile'
import { FolderPlus } from 'lucide-react'

type Props = {
  working: string
  act: (key: string, action: () => Promise<void>) => Promise<void>
  start: (name: string) => Promise<void>
}

export function ProjectActions({ working, act, start }: Props) {
  // Where no OS dialog opens here — a phone, a Python without Tk — the path is typed.
  const [typing, setTyping] = useState(remote)
  const [typed, setTyped] = useState('')

  const find = () => act('folder', async () => {
    const path = await api.browseFolder()
    if (path === null) setTyping(true)
    else if (path) await start((await api.addFolder(path)).name)
  })
  const addTyped = () => act('folder', async () => {
    await start((await api.addFolder(typed.trim())).name)
    setTyped('')
  })

  return (
    typing ? (
      <form className="flex min-w-0 items-center gap-2" onSubmit={(e) => { e.preventDefault(); void addTyped() }}>
        <input aria-label="연결할 저장소 폴더 경로" placeholder="PC의 저장소 폴더 경로" value={typed}
          onChange={(e) => setTyped(e.target.value)}
          className="h-11 w-72 min-w-0 rounded-md border border-input bg-background px-3 text-base" />
        <Btn tone="primary" type="submit" disabled={!!working || !typed.trim()}>{working === 'folder' ? '연결하는 중…' : '연결'}</Btn>
      </form>
    ) : (
      <Btn tone="primary" disabled={!!working} onClick={() => void find()} title="이 PC에서 Git 저장소 폴더 찾기">
        <FolderPlus size={18} aria-hidden />{working === 'folder' ? '폴더 고르는 중…' : '프로젝트 추가'}
      </Btn>
    )
  )
}
