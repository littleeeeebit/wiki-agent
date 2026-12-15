import { useState } from 'react'
import { Btn } from '@/components/Modal'
import * as api from '@/lib/api'
import { remote } from '@/lib/mobile'
import { go } from '@/lib/mode'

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
    <div className="project-actions">
      <div>
        <h3>Git 저장소 연결</h3>
        <p>이 컴퓨터에 있는 폴더를 고른다.</p>
        {typing ? (
          <form className="flex items-center gap-1.5" onSubmit={(e) => { e.preventDefault(); void addTyped() }}>
            <input aria-label="연결할 저장소 폴더 경로" placeholder="저장소 폴더 경로" value={typed}
              onChange={(e) => setTyped(e.target.value)}
              className="h-7 w-64 rounded-md border border-input bg-background px-2 font-mono text-[12px] text-foreground" />
            <Btn tone="primary" type="submit" disabled={!!working || !typed.trim()}>{working === 'folder' ? '연결하는 중…' : '연결'}</Btn>
          </form>
        ) : (
          <Btn tone="primary" className="font-sans" disabled={!!working} onClick={() => void find()}
            title="이 컴퓨터의 폴더 창에서 연결할 Git 저장소를 고른다">
            {working === 'folder' ? '폴더 고르는 중…' : '폴더 찾기'}
          </Btn>
        )}
      </div>
      <div>
        <h3>원샷으로 시작</h3>
        <p>빈 폴더에서 새 프로젝트를 만든다.</p>
        <Btn className="font-sans" disabled={!!working} onClick={() => go('oneshot', 'new')}
          title="원샷 창에서 빈 폴더와 만들고 싶은 것 한두 문장으로 새 저장소를 시작한다">새 프로젝트</Btn>
      </div>
    </div>
  )
}
