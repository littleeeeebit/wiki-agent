import { useContext, useEffect, useState } from 'react'
import * as api from '@/lib/api'
import { PictureRoot } from '@/lib/picture'

// `tool/main/ui_live.py`: the one candidate whose worktree runs its dev server, shown on its card.
export type Live = { state: 'off' | 'starting' | 'ready' | 'refused' | 'failed'; rid?: string; cid?: number
  url?: string; detail?: string }

/** The live dev server, read every five seconds while the panel is open; a reading keeps it from going idle. */
export function useLive(): [Live, (path: string) => void] {
  const repo = useContext(PictureRoot)
  const [live, setLive] = useState<Live>({ state: 'off' })
  const [tick, setTick] = useState(0)
  useEffect(() => {
    const timer = window.setInterval(() => setTick((n) => n + 1), 5000)
    return () => window.clearInterval(timer)
  }, [])
  useEffect(() => {
    let stale = false
    api.get('/api/ui/live', repo).then((r) => api.json<Live>(r, '실시간 화면'))
      .then((next) => { if (!stale) setLive(next) }).catch(() => {})
    return () => { stale = true }
  }, [repo, tick])
  const post = (path: string) => void api.post(path, undefined, 'POST', repo).then((r) => api.json<Live>(r, '실시간 화면'))
    .then(setLive).catch((err) => setLive({ state: 'failed', detail: String(err instanceof Error ? err.message : err) }))
  return [live, post]
}
