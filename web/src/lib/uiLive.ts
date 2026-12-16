import { useCallback, useContext, useEffect, useRef, useState } from 'react'
import type { Found } from '@/lib/uiDiff'
import * as api from '@/lib/api'
import { PictureRoot } from '@/lib/picture'

// `tool/main/ui_live.py`: the one candidate whose worktree runs its dev server, shown on its card.
export type Live = { state: 'off' | 'starting' | 'ready' | 'refused' | 'failed'; rid?: string; cid?: number
  url?: string; detail?: string; head?: string }

/** The live dev server, read every five seconds while the panel is open; a reading keeps it from going idle. */
export function useLive(): [Live, (path: string) => void] {
  const repo = useContext(PictureRoot)
  const [live, setLive] = useState<Live>({ state: 'off' })
  const generation = useRef(0)
  const [revision, setRevision] = useState(0)
  useEffect(() => () => { generation.current++ }, [repo])
  useEffect(() => {
    const ticket = generation.current
    let stale = false
    let timer: number
    const read = async () => {
      const next = await api.get('/api/ui/live', repo).then((r) => api.json<Live>(r, '실시간 화면')).catch(() => null)
      if (stale || ticket !== generation.current) return
      if (next) setLive(next)
      timer = window.setTimeout(read, next?.state === 'starting' ? 1000 : 5000)
    }
    timer = window.setTimeout(read, revision ? 1000 : 0)
    return () => { stale = true; window.clearTimeout(timer) }
  }, [repo, revision])
  const post = useCallback((path: string) => {
    const ticket = ++generation.current
    void api.post(path, undefined, 'POST', repo).then((r) => api.json<Live>(r, '실시간 화면'))
      .then((next) => { if (ticket === generation.current) setLive(next) })
      .catch((err) => { if (ticket === generation.current) setLive({ state: 'failed', detail: String(err instanceof Error ? err.message : err) }) })
      .finally(() => { if (ticket === generation.current) setRevision(ticket) })
  }, [repo])
  return [live, post]
}

// `tool/main/ui_candidates.py`'s `revise`: a person's request on a finished candidate, as text and numbered pins on
// its before or after pictures; a pin's place is a fraction of the picture, so it holds at any size.
// `screen`: which picked screen's picture, when several were picked together.
export type Pin = { side: 'before' | 'after'; width: number; x: number; y: number; note: string; screen?: string; selector?: string }

export function useFrameMenu(enabled: boolean, screen: string, width: number, origin?: string) {
  const frame = useRef<HTMLIFrameElement>(null)
  const [menu, setMenu] = useState<{ at: { x: number; y: number }; found?: Found | null; pin: Pin } | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    const heard = (e: MessageEvent) => {
      const iframe = frame.current
      if (!enabled || !iframe || e.source !== iframe.contentWindow || (origin && e.origin !== origin)) return
      if (origin && e.data?.type === 'ui-ready-failed') setFailed(true)
      if (e.data?.type !== 'ui-menu') return
      const { tag, selector, text, html, run: list, x, y, px, py } = e.data
      if (typeof selector !== 'string' || typeof tag !== 'string' || !Number.isFinite(x) || !Number.isFinite(y)) return
      const box = iframe.getBoundingClientRect(), scale = box.width / iframe.offsetWidth
      setMenu({ at: { x: box.left + x * scale, y: box.top + y * scale },
        found: { tag, selector, text: typeof text === 'string' ? text : '', html: typeof html === 'string' ? html : '',
          run: typeof list?.selector === 'string' && Number.isInteger(list.count) && list.count >= 3 ? list : null },
        pin: { side: 'after', width, x: Math.min(1, Math.max(0, Number.isFinite(px) ? px : 0.5)), y: Math.min(1, Math.max(0, Number.isFinite(py) ? py : 0.5)),
          note: '', screen, ...(origin ? { selector } : {}) } })
    }
    window.addEventListener('message', heard)
    return () => window.removeEventListener('message', heard)
  }, [enabled, width, screen, origin])
  return { frame, menu, setMenu, failed }
}
