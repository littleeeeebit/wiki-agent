import { useContext, useEffect, useState } from 'react'
import { PictureRoot } from '@/lib/picture'

// `tool/main/ui_refine.py` `Target`: an element right-clicked on the after picture or the live frame; `whole` is the
// size of its run of like siblings when the request is for every member.
export type Target = { tag: string; selector: string; text: string; html: string; whole: number; run_selector: string
  note: string; screen?: string }
export type Found = { tag: string; selector: string; text: string; html: string; run: { count: number; selector: string } | null }

/** A target from what a right-click found. */
export const targetOf = (found: Found, whole: boolean, screen?: string): Target => ({
  tag: found.tag, selector: found.selector, text: found.text, html: found.html, note: '',
  whole: whole && found.run ? found.run.count : 0, run_selector: whole && found.run ? found.run.selector : '',
  ...(screen ? { screen } : {}) })

/** A picture's address through `/api/image`, in the project the tab shows. */
export function useImage() {
  const repo = useContext(PictureRoot)
  return (path?: string) => path && repo ? `/api/image?${new URLSearchParams({ repo, path })}` : undefined
}

// `[화면 개선]`'s "how much changed": two shots drawn at one small width and compared pixel by pixel in the
// browser, so the server needs no image library. A row past the shorter shot's end counts as changed.
const WIDTH = 160
const NEAR = 48   // the summed RGB distance under which two pixels are the same

async function drawn(url: string) {
  const img = new Image()
  img.src = url
  await img.decode()
  const height = Math.max(1, Math.round(img.naturalHeight * WIDTH / Math.max(1, img.naturalWidth)))
  const canvas = document.createElement('canvas')
  canvas.width = WIDTH
  canvas.height = height
  const g = canvas.getContext('2d', { willReadFrequently: true })
  if (!g) throw new Error('no canvas')
  g.drawImage(img, 0, 0, WIDTH, height)
  return { height, data: g.getImageData(0, 0, WIDTH, height).data }
}

/** The percentage of `b` that differs from `a`. */
export async function changed(a: string, b: string): Promise<number> {
  const [x, y] = await Promise.all([drawn(a), drawn(b)])
  const rows = Math.max(x.height, y.height)
  const common = Math.min(x.height, y.height)
  let differ = (rows - common) * WIDTH
  for (let i = 0; i < common * WIDTH * 4; i += 4) {
    const d = Math.abs(x.data[i] - y.data[i]) + Math.abs(x.data[i + 1] - y.data[i + 1]) + Math.abs(x.data[i + 2] - y.data[i + 2])
    if (d > NEAR) differ++
  }
  return Math.round(differ / (rows * WIDTH) * 100)
}

/** `changed` for each pair of picture addresses: `null` until measured, `NaN` where either is missing or broken. */
export function useChanged(pairs: [string | undefined, string | undefined][]): (number | null)[] {
  const key = JSON.stringify(pairs)
  const [found, setFound] = useState<Record<string, number>>({})
  useEffect(() => {
    let stale = false
    for (const [a, b] of JSON.parse(key) as [string | undefined, string | undefined][]) {
      if (!a || !b) continue
      const put = (share: number) => { if (!stale) setFound((f) => ({ ...f, [`${a}|${b}`]: share })) }
      changed(a, b).then(put, () => put(NaN))
    }
    return () => { stale = true }
  }, [key])
  return pairs.map(([a, b]) => a && b ? found[`${a}|${b}`] ?? null : NaN)
}
