import { cn } from '@/lib/utils'

/** The two ratios a person compares at; the server still shoots and checks every width. */
export const RATIOS: [number, string][] = [[1440, 'PC'], [375, '휴대폰']]
export const PC = RATIOS[0][0]

type Finding = { tier: string; widths: number[] }

/** Widths outside the two where a floor finding shows: each a badge that opens that width's picture. */
export const brokenAt = (findings: Finding[]) => [...new Set(findings.filter((f) => f.tier === 'floor')
  .flatMap((f) => f.widths))].filter((w) => !RATIOS.some(([r]) => r === w)).sort((a, b) => a - b)

/** PC and phone tabs; a width opened from a badge shows as a third tab until another is picked. */
export function RatioTabs({ width, setWidth, broken = [] }: {
  width: number; setWidth: (w: number) => void; broken?: number[]
}) {
  const tab = (w: number, label: string, warn = false) => <button key={w} type="button" role="tab"
    aria-selected={w === width} onClick={() => setWidth(w)}
    className={cn('rounded-md border px-2.5 py-1 text-[12px]', warn && 'text-destructive',
      w === width ? 'border-primary bg-primary/10' : 'border-border hover:bg-secondary')}>{label}</button>
  return <div role="tablist" aria-label="화면비" className="mt-2 flex flex-wrap items-center gap-1">
    {RATIOS.map(([w, label]) => tab(w, label))}
    {broken.map((w) => tab(w, `${w}px에서 깨짐`, true))}
  </div>
}
