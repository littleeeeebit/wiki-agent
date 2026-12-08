import { cn } from '@/lib/utils'

/** The two ratios a person compares at; the server still shoots and checks every width. */
export const RATIOS: [number, string][] = [[1920, 'PC'], [375, '휴대폰']]
export const PC = RATIOS[0][0]
export const PC_HEIGHT = 1080
export const PHONE_HEIGHT = 812
export const frameSize = (width: number, size?: [number, number]): [number, number] =>
  size ?? [width, width < 768 ? PHONE_HEIGHT : PC_HEIGHT]

type Finding = { tier: string; widths: number[] }

/** Shot widths outside the two where a floor finding shows, each opening that width's picture. A finding at a
 * width with no shot (a host-sized window's detector runs at its own size) opens nothing, so it is left out. */
export const brokenAt = (findings: Finding[], shots: Record<string, string> = {}) => [...new Set(findings
  .filter((f) => f.tier === 'floor').flatMap((f) => f.widths))]
  .filter((w) => !RATIOS.some(([r]) => r === w) && shots[String(w)]).sort((a, b) => a - b)

/** PC and phone tabs, then a tab for each broken width and for the open width when it is neither, so the width the
 * pictures and the frame are at is always the selected tab. */
export function RatioTabs({ width, setWidth, broken = [] }: {
  width: number; setWidth: (w: number) => void; broken?: number[]
}) {
  const tab = (w: number, label: string, warn = false) => <button key={w} type="button" role="tab"
    aria-selected={w === width} onClick={() => setWidth(w)}
    className={cn('rounded-md border px-2.5 py-1 text-[12px]', warn && 'text-destructive',
      w === width ? 'border-primary bg-primary/10' : 'border-border hover:bg-secondary')}>{label}</button>
  const stray = !RATIOS.some(([r]) => r === width) && !broken.includes(width)
  return <div role="tablist" aria-label="화면비" className="mt-2 flex flex-wrap items-center gap-1">
    {RATIOS.map(([w, label]) => tab(w, label))}
    {broken.map((w) => tab(w, `${w}px에서 깨짐`, true))}
    {stray && tab(width, `${width}px`)}
  </div>
}
