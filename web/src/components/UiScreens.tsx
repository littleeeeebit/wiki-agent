import { Btn } from '@/components/Modal'
import type { Screen } from '@/components/UiImprove'
import { rootOf } from '@/lib/uiLive'
import { cn } from '@/lib/utils'

export type ScreenPosition = {
  selected: string; setSelected: (name: string) => void
  width: number; setWidth: (width: number) => void
}

const reasons = new Map(Object.entries({
  state_layout: '배치', state_type: '글자', shell: '공통 메뉴', 'missing-keep-actions': '기능 접근', 'visual-review': '시각 검토',
  'duplicate-action': '중복 기능', 'horizontal-overflow': '화면 넘침', 'requested-size': '요청한 크기',
}))

export function ScreenProblems({ problems, screens, select, t, repair, working }: {
  problems: string[]; screens: Screen[]; select: (name: string) => void; t: (s: string) => string
  repair?: () => void; working: boolean
}) {
  const groups = new Map<string, string[]>()
  const names = screens.map(s => s.name).sort((a, b) => b.length - a.length)
  for (const p of problems) {
    const name = names.find(n => p.startsWith(n + ' · ')) ?? ''
    if (!groups.has(name)) groups.set(name, [])
    groups.get(name)!.push(name ? p.slice((name + ' · ').length) : p)
  }
  return <details className="min-w-0 text-sm open:basis-full">
    <summary className="cursor-pointer py-1 font-medium text-wait">적용 전 확인 · {groups.has('') ? '' : `화면 ${groups.size}개 · `}지적 {problems.length}건</summary>
    <ul className="mt-1 max-h-64 divide-y divide-border overflow-auto [overflow-wrap:anywhere]">
      {Array.from(groups, ([name, rows]) => <li key={name} className="flex flex-wrap items-baseline gap-x-4 py-1">
        {name && <button type="button" onClick={() => select(name)}
          className="py-1 text-start font-medium text-primary underline underline-offset-4">{t(name)}</button>}
        <details className="min-w-0 flex-1 basis-44">
          <summary className="cursor-pointer py-1 text-muted-foreground">
            {[...new Set(rows.map(row => reasons.get(row.split(' · ', 1)[0]) ?? '세부 내용'))].join(' · ')} {rows.length}건
          </summary>
          {rows.map((row, i) => <p key={i} className="mb-1.5">{row}</p>)}
        </details>
      </li>)}
    </ul>
    {repair && <Btn disabled={working} className="mt-2" onClick={repair}>문제 있는 화면만 보정</Btn>}
  </details>
}

export function ScreenLayers({ screens, screen, select, t, label = t, disabled }: {
  screens: Screen[]; screen: Screen; select: (s: Screen) => void; t: (name: string) => string
  label?: (name: string) => string; disabled?: boolean
}) {
  const root = rootOf(screen, screens)
  const roots = screens.map(s => rootOf(s, screens))
  const windows = screens.filter((s, i) => s === roots[i])
  const states = screens.filter((s, i) => s !== root && roots[i] === root)
  const field = 'min-w-0 max-w-full rounded-md border border-input bg-background px-2 py-1.5 text-[13px]'
  return <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1">
    <select className={cn(field, 'flex-1 @2xl:hidden')} aria-label="고른 화면" value={root.name} disabled={disabled}
      onChange={e => select(windows.find(s => s.name === e.target.value)!)}>
      {windows.map(s => <option key={s.name} value={s.name}>{label(s.name)}</option>)}
    </select>
    <div role="tablist" aria-label="고른 화면" className="hidden max-h-20 min-w-0 max-w-full flex-wrap items-center gap-1 overflow-y-auto @2xl:flex">
      {windows.map(s => <button key={s.name} type="button" role="tab" aria-selected={s === root} title={t(s.name)}
        disabled={disabled} onClick={() => select(s)} className={cn('max-w-52 shrink-0 truncate rounded-md px-2.5 py-1.5 text-[13px]',
          s === root ? 'bg-secondary font-medium text-foreground' : 'text-muted-foreground hover:bg-secondary/60 hover:text-foreground')}>
        {label(s.name)}</button>)}
    </div>
    {states.length > 0 && <select aria-label={`${t(root.name)} 세부 상태`} className={cn(field, 'max-w-[min(18rem,50%)] @2xl:max-w-[min(18rem,100%)]')}
      value={screen.name} disabled={disabled} onChange={e => select(screens.find(s => s.name === e.target.value)!)}>
      <option value={root.name}>기본 · 세부 상태 {states.length}개</option>
      {states.map(s => <option key={s.name} value={s.name}>{label(s.name)}</option>)}
    </select>}
  </div>
}
