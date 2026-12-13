import assert from 'node:assert/strict'
import test from 'node:test'
import { diffFrames } from '../src/lib/uiDiff.ts'

const dark = [0x14161a, 0xeceae5]
const light = [0xf5f4f1, 0x16181d]
const columns = [8, 60, 112].flatMap(x => [24, 44, 64, 84, 104].map(y => [x, y, 36, 4]))
const header = [8, 6, 96, 7]
const grid = [header, ...columns]
const spread = [32, 88].flatMap(x => [12, 40, 68, 96].map(y => [x, y, 44, 8]))

function frame(boxes, palette = dark, height = 120) {
  const width = 160
  const data = new Uint8ClampedArray(width * height * 4)
  for (let i = 0; i < width * height; i++) {
    const x = i % width, y = Math.floor(i / width)
    const ink = boxes.some(([l, t, w, h]) => x >= l && x < l + w && y >= t && y < t + h)
    const c = palette[ink ? 1 : 0]
    data.set([c >> 16, (c >> 8) & 255, c & 255, 255], i * 4)
  }
  return { width, height, data }
}

const original = frame(grid)

test('identical frames', () => {
  assert.deepEqual(diffFrames(original, original), { structural: 0, colorShift: 0, themeFlip: null })
})

test('inversion and real theme palettes preserve structure in both directions', () => {
  for (const palette of [dark.map(c => 0xffffff - c), light]) {
    const swapped = frame(grid, palette)
    const forward = diffFrames(original, swapped)
    const reverse = diffFrames(swapped, original)
    assert.ok(forward.structural <= 8 && reverse.structural <= 8)
    assert.equal(forward.themeFlip, 'dark-to-light')
    assert.equal(reverse.themeFlip, 'light-to-dark')
    assert.equal(forward.colorShift, 100)
  }
})

test('three sparse columns become two, with and without a theme change', () => {
  for (const palette of [dark, light]) {
    const result = diffFrames(original, frame(spread, palette))
    assert.ok(result.structural >= 55, JSON.stringify(result))
    assert.equal(result.themeFlip, palette === dark ? null : 'dark-to-light')
  }
})

test('moving only the header is a local change', () => {
  const result = diffFrames(original, frame([[52, 10, 96, 7], ...columns]))
  assert.ok(result.structural >= 10 && result.structural <= 45, JSON.stringify(result))
  assert.equal(result.themeFlip, null)
})

test('extra blank rows count only toward color, extra content changes structure', () => {
  assert.equal(diffFrames(frame([]), frame([], light)).structural, 0)
  const padded = frame(grid, dark, 240)
  assert.deepEqual(diffFrames(original, padded), { structural: 0, themeFlip: null, colorShift: 50 })
  const longer = frame([...grid, [8, 135, 100, 12]], dark, 240)
  assert.ok(diffFrames(original, longer).structural > 0)
  assert.deepEqual(diffFrames(original, longer), diffFrames(longer, original))
})
