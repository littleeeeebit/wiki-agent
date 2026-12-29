import { useCallback, useContext, useEffect, useRef, useState } from 'react'
import type { Candidates, Item } from '@/components/UiCandidates'
import type { Screen } from '@/components/UiImprove'
import type { Found, Target } from '@/lib/uiDiff'
import * as api from '@/lib/api'
import { PictureRoot } from '@/lib/picture'

// The mockup response blocks submission URLs with form-action 'none'.
export const MOCKUP_SANDBOX = 'allow-scripts allow-forms'

// A path may have several real windows. Only the capture's explicit state_of edge groups them.
export function rootOf<T extends { name: string; state_of?: string }>(screen: T, screens: T[]) {
  const seen = new Set<string>()
  let root = screen
  while (root.state_of) {
    seen.add(root.name)
    const next = screens.find(s => s.name === root.state_of)
    if (!next) break
    if (seen.has(next.name)) return screen
    root = next
  }
  return root
}

export const previewFile = (i: Item, name: string) => i.mockups?.[name] || i.views?.[name]?.mockup ||
  (i.state === 'queued' && (i.studio?.completed_screens?.[name] || (i.studio?.keystone === name && i.studio.draft_html)))
export const hasHtml = (i: Item) => !!i.mockups || Object.values(i.views ?? {}).some(v => v.mockup)
export const interactive = (c?: Candidates) => c?.items.some(i => i.state !== 'dropped' && (c.progressive || hasHtml(i)))
export const complete = (i: Item, screens: Screen[]) => i.state === 'done' && screens.every(s => previewFile(i, s.name))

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

function picked(data: Partial<Found> | null): Found | null {
  if (typeof data?.selector !== 'string' || !data.selector || typeof data.tag !== 'string') return null
  const { tag, selector, text, html, context, run } = data
  return { tag: tag.slice(0, 48), selector: selector.slice(0, 1500),
    text: typeof text === 'string' ? text.slice(0, 160) : '', html: typeof html === 'string' ? html.slice(0, context ? 4096 : 800) : '',
    context: typeof context === 'string' ? context.slice(0, 2400) : undefined,
    run: typeof run?.selector === 'string' && Number.isInteger(run.count) && run.count >= 3
      ? { selector: run.selector.slice(0, 1500), count: run.count } : null }
}

export function useFrameMenu(enabled: boolean, screen: string, width: number, origin?: string,
  navigate?: (name: string, href: string) => void, escape?: () => void) {
  const frame = useRef<HTMLIFrameElement>(null)
  const [menu, setMenu] = useState<{ at: { x: number; y: number }; found?: Found | null; parents?: Found[]; pin: Pin } | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    const heard = (e: MessageEvent) => {
      const iframe = frame.current
      if (!iframe || e.source !== iframe.contentWindow || (origin && e.origin !== origin)) return
      if (e.data?.type === 'ui-escape') escape?.()
      if (navigate && e.data?.type === 'ui-open' && typeof e.data.href === 'string')
        navigate(typeof e.data.screen === 'string' ? e.data.screen : '', e.data.href)
      if (!enabled) return
      if (e.data?.type === 'ui-missing') setFailed(true)
      if (e.data?.type === 'ui-located') setFailed(false)
      if (origin && e.data?.type === 'ui-ready-failed') setFailed(true)
      if (e.data?.type !== 'ui-menu') return
      const { x, y, px, py, parents: list } = e.data
      const found = picked(e.data)
      if (!found || !Number.isFinite(x) || !Number.isFinite(y)) return
      const parents = Array.isArray(list) ? list.slice(0, 12).map(picked).filter(p => p !== null) : []
      const box = iframe.getBoundingClientRect(), scale = box.width / iframe.offsetWidth
      if (!scale) return
      setMenu({ at: { x: box.left + x * scale, y: box.top + y * scale }, found, parents,
        pin: { side: 'after', width, x: Math.min(1, Math.max(0, Number.isFinite(px) ? px : 0.5)), y: Math.min(1, Math.max(0, Number.isFinite(py) ? py : 0.5)),
          note: '', screen, ...(origin ? { selector: found.selector } : {}) } })
    }
    window.addEventListener('message', heard)
    return () => window.removeEventListener('message', heard)
  }, [enabled, width, screen, origin, navigate, escape])
  return { frame, menu, setMenu, failed }
}

const names = new Map(Object.entries({
  button: '버튼', summary: '펼침 버튼', details: '펼침 패널', dialog: '대화창', section: '영역', article: '항목', div: '영역',
  nav: '메뉴', a: '링크', form: '입력 영역', input: '입력란', textarea: '입력란', img: '그림', svg: '그림',
  body: '화면 전체', main: '본문', header: '머리글', footer: '바닥글', fieldset: '입력 그룹',
  select: '선택 목록', p: '문단', li: '목록 항목', dl: '설명 목록',
}))
export const partLabel = (p: Pick<Target, 'tag' | 'text'>) => {
  const text = Array.from(p.text)
  return [names.get(p.tag) ?? '요소', text.length > 52 ? text.slice(0, 52).join('').trimEnd() + '…' : p.text].filter(Boolean).join(' · ')
}

export type Edit = Target & { screen: string; width: number }
export type Draft = { batch_id: string; round: number; targets: Edit[]; linked: boolean }
type Drafts = Record<number, Draft>
export const editsOf = (item: Item['request']) =>
  item?.targets?.map(e => ({ ...e, screen: e.screen!, width: e.width ?? 0 })) ?? []

// A successful POST only starts the worker. The saved round is the receipt, even after a reload.
export function useEditQueue(run: string, items: Item[], item: Item) {
  const key = `ui-edits:${useContext(PictureRoot)}:${run}`
  const [drafts, setDrafts] = useState<Drafts>(() => {
    let saved: Drafts = {}
    try { saved = JSON.parse(sessionStorage.getItem(key) || '{}') ?? {} } catch { /* Storage unavailable. */ }
    for (const { id, request, rounds, state } of items) {
      if ((state === 'revise' || state === 'built') && request?.batch_id && rounds?.length && !saved[id])
        saved[id] = { batch_id: request.batch_id, targets: editsOf(request), linked: !!request.linked, round: rounds.at(-1)!.n }
    }
    return saved
  })
  const current = (i: Item) => {
    const draft = drafts[i.id]
    if (draft?.targets?.length && !i.rounds?.some(r => r.request?.batch_id === draft.batch_id)) return draft
  }
  const kept = items.filter(current).map(i => [i.id, drafts[i.id]])
  const stored = kept.length ? JSON.stringify(Object.fromEntries(kept)) : ''
  useEffect(() => {
    try {
      if (stored) sessionStorage.setItem(key, stored)
      else sessionStorage.removeItem(key)
    } catch { /* Keep the in-memory draft when tab storage is unavailable. */ }
  }, [key, stored])
  const draft = current(item)
  const targets = draft?.targets ?? []
  const stale = !!draft && draft.round !== item.rounds?.at(-1)?.n
  const update = (targets: Edit[], linked = draft?.linked ?? false) => {
    const next = { ...drafts }
    if (targets.length) next[item.id] = { batch_id: draft?.batch_id ?? crypto.randomUUID(),
      round: draft?.round ?? item.rounds!.at(-1)!.n, targets, linked }
    else delete next[item.id]
    setDrafts(next)
  }
  return { current, draft, stale, targets, update }
}
