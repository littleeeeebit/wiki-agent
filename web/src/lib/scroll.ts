import { useCallback, useLayoutEffect, useReducer, useRef } from 'react'

/** A missing position means this pane follows the latest output. */
export function useAutoScroll(reading: Map<string, number>, key: string) {
  const viewport = useRef<HTMLDivElement>(null)
  const [, refresh] = useReducer((n: number) => n + 1, 0)
  const follow = !reading.has(key)
  const setFollow = useCallback((enabled: boolean) => {
    if (enabled) reading.delete(key)
    else reading.set(key, viewport.current?.scrollTop ?? 0)
    refresh()
  }, [reading, key])

  useLayoutEffect(() => {
    const el = viewport.current
    if (follow || !el) return
    // History can arrive after the pane becomes visible. Keep the saved
    // offset until the restored content is tall enough to reach it.
    const restore = () => {
      const top = reading.get(key)
      if (top != null && el.clientHeight) el.scrollTop = top
    }
    const remember = () => {
      if (el.clientHeight && el.scrollHeight > el.clientHeight && reading.has(key))
        reading.set(key, el.scrollTop)
    }
    const observer = new ResizeObserver(restore)
    observer.observe(el)
    if (el.firstElementChild) observer.observe(el.firstElementChild)
    restore()
    el.addEventListener('scroll', remember)
    return () => {
      observer.disconnect()
      el.removeEventListener('scroll', remember)
    }
  }, [follow, reading, key])

  return { viewport, follow, setFollow }
}
