import { useContext, useEffect, useState } from 'react'
import { PictureRoot } from './picture.ts'

// `tool/main/ui_refine.py` `Target`: an element right-clicked on the after picture or the live frame; `whole` is the
// size of its run of like siblings when the request is for every member.
export type Target = { tag: string; selector: string; text: string; html: string; whole: number; run_selector: string
  note: string; screen?: string; context?: string; width?: number
  take?: { source: number; round: number; screen: string; part: string; element: Target } }
export type Found = { tag: string; selector: string; text: string; html: string; context?: string; run: { count: number; selector: string } | null }

/** A target from what a right-click found. */
export const targetOf = (found: Found, whole: boolean, screen?: string): Target => ({
  tag: found.tag, selector: found.selector, text: found.text, html: found.html, note: '',
  ...(found.context ? { context: found.context } : {}),
  whole: whole && found.run ? found.run.count : 0, run_selector: whole && found.run ? found.run.selector : '',
  ...(screen ? { screen } : {}) })

/** A picture's address through `/api/image`, in the project the tab shows. */
export function useImage() {
  const repo = useContext(PictureRoot)
  return (path?: string) => path && repo ? `/api/image?${new URLSearchParams({ repo, path })}` : undefined
}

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
  return g.getImageData(0, 0, WIDTH, height)
}

export type ThemeFlip = 'dark-to-light' | 'light-to-dark' | null
export type DiffResult = { structural: number; themeFlip: ThemeFlip; colorShift: number }
export type PixelFrame = { width: number; height: number; data: Uint8ClampedArray }
export type Measurement = DiffResult | null | 'error'

const TILE = 8
const ACTIVE = 0.035
const FLOOR = 32
const NOISE = 8

function features(frame: PixelFrame, w: number) {
  const { data, height } = frame
  const light = new Float64Array(w * height)
  const edge = new Float64Array(light.length)
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < w; x++) {
      const i = (y * frame.width + x) * 4
      light[y * w + x] = 0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2]
    }
  }
  // Sobel magnitudes survive contrast reversal. Replicate the border to avoid artificial outlines.
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < w; x++) {
      const i = y * w + x
      const u = y ? i - w : i, d = y + 1 < height ? i + w : i
      const l = x ? -1 : 0, r = x + 1 < w ? 1 : 0
      const gx = light[u+r] - light[u+l] + 2 * (light[i+r] - light[i+l]) + light[d+r] - light[d+l]
      const gy = light[d+l] - light[u+l] + 2 * (light[d] - light[u]) + light[d+r] - light[u+r]
      edge[i] = Math.hypot(gx, gy)
    }
  }
  // Blank padding must not change the contrast scale of existing edges.
  const edges = edge.filter(value => value > NOISE).sort()
  const scale = edges.length ? Math.max(FLOOR, edges[Math.ceil(edges.length * 0.95) - 1]) : FLOOR
  return { light, edge, scale }
}

function correlation(varA: number, varB: number, covariance: number) {
  if (varA < 4 || varB < 4) return varA < 4 && varB < 4 ? 1 : 0
  return Math.min(1, Math.abs(covariance) / Math.sqrt(varA * varB))
}

export function diffFrames(a: PixelFrame, b: PixelFrame): DiffResult {
  const w = Math.min(a.width, b.width)
  const commonH = Math.min(a.height, b.height), maxH = Math.max(a.height, b.height)
  if (!w || !maxH) return { structural: 0, themeFlip: null, colorShift: 0 }
  const first = features(a, w), second = features(b, w)
  let differ = (maxH - commonH) * w
  let sumA = 0, sumB = 0, total = 0, active = 0
  // Start a separate tile grid at the shorter frame's end, even for a partial last row.
  for (let top = 0; top < maxH;) {
    const extra = top >= commonH
    const bottom = Math.min(top + TILE, extra ? maxH : commonH)
    for (let left = 0; left < w; left += TILE) {
      const right = Math.min(left + TILE, w)
      const n = (right - left) * (bottom - top)
      let contentA = 0, contentB = 0, energy = 0, gap = 0
      let sa = 0, sb = 0, aa = 0, bb = 0, ab = 0
      for (let y = top; y < bottom; y++) {
        for (let x = left; x < right; x++) {
          const i = y * w + x
          const ga = first.edge[i] ?? 0, gb = second.edge[i] ?? 0
          // Bright text must not push low-contrast card outlines out of the content mask.
          if (ga > NOISE) contentA++
          if (gb > NOISE) contentB++
          if (extra) continue
          const na = Math.min(1, ga / first.scale), nb = Math.min(1, gb / second.scale)
          energy += na + nb
          gap += Math.abs(na - nb)
          const la = first.light[i], lb = second.light[i]
          sa += la
          sb += lb
          aa += la * la
          bb += lb * lb
          ab += la * lb
          const p = (y * a.width + x) * 4, q = (y * b.width + x) * 4
          const rgb = Math.abs(a.data[p] - b.data[q]) + Math.abs(a.data[p+1] - b.data[q+1])
            + Math.abs(a.data[p+2] - b.data[q+2])
          if (rgb > NEAR) differ++
        }
      }
      sumA += sa
      sumB += sb
      if (Math.max(contentA, contentB) < ACTIVE * n) continue
      active++
      if (extra) {
        total++
        continue
      }
      const gDiff = gap / Math.max(energy, 0.15 * n)
      const r = correlation(aa/n - (sa/n)**2, bb/n - (sb/n)**2, ab/n - (sa/n)*(sb/n))
      total += Math.min(1, 0.55 * gDiff + 0.45 * (1 - r))
    }
    top = bottom
  }
  const meanA = commonH ? sumA / (w * commonH) : 0
  const meanB = commonH ? sumB / (w * commonH) : 0
  const themeFlip = meanA < 115 && meanB > 140 && meanB - meanA >= 60 ? 'dark-to-light'
    : meanA > 140 && meanB < 115 && meanA - meanB >= 60 ? 'light-to-dark' : null
  return { structural: active ? Math.round(100 * total / active) : 0, themeFlip,
    colorShift: Math.round(100 * differ / (w * maxH)) }
}

export async function changed(a: string, b: string): Promise<DiffResult> {
  const [x, y] = await Promise.all([drawn(a), drawn(b)])
  return diffFrames(x, y)
}

export function useChanged(pairs: [string | undefined, string | undefined][]): Measurement[] {
  const key = JSON.stringify(pairs)
  const [found, setFound] = useState<Record<string, DiffResult | 'error'>>({})
  useEffect(() => {
    let stale = false
    for (const [a, b] of JSON.parse(key) as [string | undefined, string | undefined][]) {
      if (!a || !b) continue
      const put = (share: DiffResult | 'error') => { if (!stale) setFound((f) => ({ ...f, [`${a}|${b}`]: share })) }
      changed(a, b).then(put, () => put('error'))
    }
    return () => { stale = true }
  }, [key])
  return pairs.map(([a, b]) => a && b ? found[`${a}|${b}`] ?? null : 'error')
}
