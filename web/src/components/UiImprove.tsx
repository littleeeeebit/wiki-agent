import { useContext, useEffect, useState } from 'react'
import { Btn, Zoom } from '@/components/Modal'
import { Picture } from '@/components/Picture'
import { Questions } from '@/components/Questions'
import { Toolbar, type Choice } from '@/components/Toolbar'
import { CandidateList, CandidateStart, Said, namesOf, type Candidates } from '@/components/UiCandidates'
import * as api from '@/lib/api'
import { useOverlay } from '@/lib/overlay'
import { PictureRoot } from '@/lib/picture'
import { cn } from '@/lib/utils'

// `tool/main/ui_improve.py`: one diagnosis of one repository at one base commit.
type Tier = 'floor' | 'reflex' | 'finish'
type Finding = { source: 'detect' | 'page' | 'critic'; tier: Tier; what: string; widths: number[]
  rule?: string; name?: string; where?: string; fix?: string; screen?: string; label?: string }
type Route = { name: string; path: string; ready?: string; size?: [number, number] }
/** Each proposed screen shot once before the pick: its picture, or the error its script or page met. */
type Previews = { screens: { name: string; picture?: string; fault?: string; errors?: string[] }[]; fault: string }
type Profile = { command: string; seed?: string; routes: Route[]; note: string }
type Screen = Route & { shots: Record<string, string>; findings: Finding[]; kept: Record<string, number> }
type Run = { id: string; state: 'running' | 'waiting' | 'stopped' | 'done'; phase: string; base?: string; branch?: string
  proposed?: Profile; previews?: Previews; profile?: Profile; screens?: Screen[]; live?: { phase: string }; candidates?: Candidates
  stale?: { tip: string; files: string[] }; task?: string; role?: Choice
  stopped?: { reason: string; detail: string } | null }
const ROLE: Choice = { model: 'opus', effort: 'high' }   // the server's `ROLE`, until a run has chosen another

const box = 'not-prose rounded-md border border-border bg-card p-3 text-[12.5px]'
const STATE: Record<string, string> = { running: '진행 중', waiting: '확인 대기', stopped: '멈춤', done: '완료' }
const STOP_REASON: Record<string, string> = { cancelled: '사람이 멈췄다', restart: '서버가 다시 시작됐다 — [재개] 로 잇는다' }
const PHASE: Record<string, string> = { base: '기준 커밋', profile: '화면 프로필 제안', preview: '화면 미리 찍기', confirm: '화면 고르기',
  shoot: '촬영·검사', critique: '비평', identity: '추천 축 고르는 중', presets: '프리셋 고르기', build: '후보 만들기',
  done: '끝' }
const STEPS = ['화면', '프리셋', '후보', '비교', '채택']
const DEPTHS: Record<string, string> = { polish: '다듬기 — 발견된 것만', restyle: '스타일 — 배치는 그대로',
  full: '전면 — 구성까지' }

/** Which of `STEPS` the run is on: the screen, then its presets, its candidates, comparing them, adopting one. */
function stepOf(run: Run): number {
  if (run.candidates?.adopted) return 4
  if (!run.candidates || ['base', 'profile', 'confirm'].includes(run.phase)) return 0
  if (['shoot', 'critique', 'identity', 'presets'].includes(run.phase)) return 1
  return run.phase === 'build' ? 2 : 3
}

function Steps({ at }: { at: number }) {
  return <ol aria-label="단계" className="flex flex-wrap items-center gap-1 text-[12px]">
    {STEPS.map((s, i) => <li key={s} aria-current={i === at ? 'step' : undefined} className={cn(
      'rounded-md border px-2 py-0.5', i === at ? 'border-primary bg-primary/10 font-semibold'
        : i < at ? 'border-border text-muted-foreground' : 'border-dashed border-border text-faint')}>
      {i + 1} {s}</li>)}
  </ol>
}const TIER: Record<Tier, { label: string; note: string }> = {
  floor: { label: '바닥 기준', note: '고치기 전에는 내보내지 않는다' },
  reflex: { label: '생성형 기본값', note: '근거를 남기면 둘 수 있다' },
  finish: { label: '마감', note: '보고만 한다' },
}
const SOURCE: Record<Finding['source'], string> = { detect: 'Impeccable', page: '화면 검사', critic: '비평' }
const KEPT: Record<string, string> = { links: '링크', fields: '입력칸', buttons: '버튼', testids: '테스트 id',
  headings: '제목', text: '글줄' }

/** The `[화면 개선]` focus's diagnosis: who comes here wants to see, per screen, what reads as generated or hard
 *  to read, with the shot and the reason, before anything is changed. Nothing here edits the project. */
export function UiSurvey({ repo, korean, busy, options }: {
  repo: string; korean: boolean; busy: boolean; options: api.Options | null
}) {
  const [runs, setRuns] = useState<Run[] | null>(null)
  const [picked, setRole] = useState<Choice | null>(null)
  const role = picked ?? runs?.[0]?.role ?? ROLE   // the last run's model until the person picks one
  const [widths, setWidths] = useState<number[]>([])
  const [fault, setFault] = useState('')
  const [working, setWorking] = useState(false)
  const [revision, setRevision] = useState(0)
  useEffect(() => {
    let stale = false
    let timer: number | undefined
    const read = () => api.get('/api/ui/runs', repo)
      .then((r) => api.json<{ repo: string; widths: number[]; runs: Run[] }>(r, '화면 진단'))
      .then((next) => {
        if (stale || next.repo !== repo) return   // an answer for the project this panel no longer shows
        setRuns(next.runs); setWidths(next.widths); setFault('')
        if (next.runs[0]?.state === 'running') timer = window.setTimeout(read, 3000)
      }).catch((err) => { if (!stale) setFault(String(err instanceof Error ? err.message : err)) })
    void read()
    return () => { stale = true; window.clearTimeout(timer) }
  }, [repo, revision])
  async function act(path: string, body?: unknown, method = 'POST') {
    setWorking(true)
    try {
      await api.post(path, body, method, repo).then((r) => api.json(r, '화면 진단'))
      setFault('')
    } catch (err) { setFault(String(err instanceof Error ? err.message : err)) }
    finally { setWorking(false); setRevision((n) => n + 1) }
  }
  const latest = runs?.[0]
  const open = latest && (latest.state === 'running' || latest.state === 'waiting')
  return <div className="mb-5 space-y-3">
    <div className={box}>
      <p>화면마다 찍어서 생성형 티·가독성·위계·여백 문제를 근거와 함께 보여 준다. 진단은 프로젝트 파일을 바꾸지 않는다.</p>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        <span className="text-muted-foreground">모델</span>
        <Toolbar value={role} options={options} busy={busy || working || !!open}
          onChange={(next) => setRole({ model: next.model, effort: next.effort })} />
        <Btn tone="primary" disabled={busy || working || !runs || !!open || !role.model}
          title={open ? '진행 중인 진단이 끝나거나 멈춘 뒤 시작한다' : '읽기 전용 — 화면 프로필 제안, 촬영, 검사, 비평'}
          onClick={() => void act('/api/ui/runs', { request_id: crypto.randomUUID(), role })}>화면 진단 시작</Btn>
      </div>
      {fault && <p role="alert" className="mt-2 whitespace-pre-wrap break-words text-destructive">{fault}</p>}
      {!runs && !fault && <p role="status" className="mt-2 text-faint">진단 기록을 읽는 중…</p>}
      {runs && !latest && <p className="mt-2 text-faint">이 프로젝트의 화면 진단이 아직 없다.</p>}
    </div>
    {latest && <PictureRoot.Provider value={repo}>
      <Report key={latest.id} run={latest} widths={widths} korean={korean} working={working} onAct={act} />
    </PictureRoot.Provider>}
  </div>
}

function Report({ run, widths, korean, working, onAct }: {
  run: Run; widths: number[]; korean: boolean; working: boolean
  onAct: (path: string, body?: unknown, method?: string) => Promise<void>
}) {
  const findings = (run.screens ?? []).flatMap((s) => s.findings)
  const items = run.candidates?.items ?? []
  const originals = [...findings.flatMap((f) => [f.what, f.fix ?? '', f.name ?? '', f.label ?? '']),
    run.proposed?.note ?? '', ...(run.proposed?.routes ?? []).map((r) => r.name),
    ...(run.previews?.screens ?? []).flatMap((s) => [s.fault ?? '', ...(s.errors ?? [])]), run.candidates?.identity ?? '', run.candidates?.label ?? '',
    ...(run.candidates?.recommended ?? []).flatMap((a) => [a.label, a.brief]),
    ...items.flatMap((i) => [i.brief, i.summary ?? '', i.label ?? '', i.aim ?? '',
      ...(i.rounds ?? []).flatMap((r) => [r.summary, r.label ?? '']), ...(i.variants?.items ?? []).flatMap((v) => [v.summary, v.label ?? ''])])]
  const chosen = namesOf(run.candidates).flatMap((n) => run.screens?.filter((s) => s.name === n) ?? [])
  const reported = chosen.length ? chosen : run.screens ?? []   // a run from before the screen was picked first shows all
  const translated = useOverlay(originals, korean)
  const overlay = new Map(originals.map((text, i) => [text, translated[i]]))
  const t = (text: string) => overlay.get(text) ?? text
  return <section aria-label="화면 진단" className="space-y-3">
    <div className={box}>
      <Steps at={stepOf(run)} />
      <div className="mt-2 flex flex-wrap items-center gap-2 font-heading text-[13px] font-semibold">
        <span role="status">{STATE[run.state] ?? run.state}{run.state !== 'done' && ` · ${PHASE[run.phase] ?? run.phase}`}
          {run.state === 'running' && run.live?.phase && <span className="font-normal text-muted-foreground"> · {run.live.phase}</span>}</span>
        {run.role && <span className="font-normal text-muted-foreground">{run.role.model} · {run.role.effort}</span>}
        <span className="ml-auto font-mono text-[10.5px] font-normal text-muted-foreground">{run.id}</span>
      </div>
      <div className="mt-2 flex flex-wrap gap-2">
        {(run.state === 'running' || run.state === 'waiting') &&
          <Btn disabled={working} onClick={() => void onAct(`/api/ui/runs/${run.id}/cancel`)}>멈추기</Btn>}
        {run.state === 'stopped' && run.phase in PHASE && run.phase !== 'confirm' && run.phase !== 'done' &&
          <Btn disabled={working} onClick={() => void onAct(`/api/ui/runs/${run.id}/resume`)}>재개</Btn>}
      </div>
      {run.state === 'stopped' && run.stopped && <Stopped text={
        (run.stopped.detail && run.stopped.detail !== run.stopped.reason ? run.stopped.detail : STOP_REASON[run.stopped.reason])
        || run.stopped.detail || run.stopped.reason} />}
      {run.base && <p className="mt-2 text-faint">기준 커밋 <span className="font-mono">{run.base.slice(0, 12)}</span>
        {run.branch && ` · ${run.branch}`}</p>}
    </div>
    {run.state === 'waiting' && run.phase === 'confirm' && run.proposed &&
      <ProfileForm proposed={run.proposed} previews={run.previews} note={t(run.proposed.note)} t={t} working={working}
        onConfirm={(profile) => void onAct(`/api/ui/runs/${run.id}/profile`, profile, 'PUT')} />}
    {run.state === 'done' && !run.candidates && !!run.screens?.length &&
      <CandidateStart screens={run.screens} runId={run.id} working={working} onAct={onAct} />}
    {run.state === 'waiting' && run.phase === 'presets' && run.candidates?.recommended &&
      <AxisPick candidates={run.candidates} korean={korean} working={working} t={t}
        onPick={(axes) => void onAct(`/api/ui/runs/${run.id}/candidates/axes`, { axes }, 'PUT')} />}
    {run.candidates && chosen.length > 0 && !!run.candidates.items.length && <CandidateList runId={run.id}
      done={run.state === 'done'} candidates={run.candidates} screens={chosen} widths={widths} working={working}
      onAct={onAct} t={t} korean={korean} stale={run.stale} task={run.task} />}
    {reported.length > 0 && <details className={box} open={!run.candidates}>
      <summary className="cursor-pointer font-heading text-[13px] font-semibold">진단 보고서
        <span className="font-normal text-muted-foreground"> · {reported.map((s) => s.name).join(', ')}</span></summary>
      <div className="mt-2 space-y-3">
        {reported.map((s) => <ScreenReport key={s.path} screen={s} widths={widths} t={t} />)}</div>
    </details>}
  </section>
}

/** Why the run stopped: its first line, the command's own output folded under it. */
function Stopped({ text }: { text: string }) {
  const [head, ...rest] = text.split('\n')
  const log = rest.join('\n').trim()
  return <div className="mt-2 break-words text-destructive">
    <p>{head}</p>
    {log && <details className="mt-1 text-muted-foreground">
      <summary className="cursor-pointer">자세히</summary>
      <pre className="mt-1 whitespace-pre-wrap font-mono text-[11.5px]">{log}</pre>
    </details>}
  </div>
}

/** The model's proposal, as the person leaves it: one command, one screen a line as `name | path`. */
function ProfileForm({ proposed, previews, note, t, working, onConfirm }: {
  proposed: Profile; previews?: Previews; note: string; t: (s: string) => string; working: boolean
  onConfirm: (p: Profile & { screens: string[]; depth: string }) => void
}) {
  const [command, setCommand] = useState(proposed.command)
  // A ready script travels by its tag on the line, `준비 N`: a rename keeps it, a deleted line drops it, and the
  // person may move it; nothing is matched by name or path.
  const scripts = proposed.routes.flatMap((r) => r.ready ? [r.ready] : [])
  const tagged = (r: Route) => (r.ready ? ` | 준비 ${scripts.indexOf(r.ready) + 1}` : '')
    + (r.size ? ` | ${r.size[0]}x${r.size[1]}` : '')
  const [routes, setRoutes] = useState(proposed.routes.map((r) => `${r.name} | ${r.path}${tagged(r)}`).join('\n'))
  const parsed: (Route & { tag?: string })[] = routes.split('\n').map((l) => l.trim()).filter(Boolean).map((l) => {
    const [name = '', path = '', ...tags] = l.split('|').map((p) => p.trim())
    let ready: string | undefined, size: [number, number] | undefined, tag = ''
    for (const x of tags.filter(Boolean)) {
      const n = /^준비 (\d+)$/.exec(x)?.[1], s = /^(\d+)x(\d+)$/.exec(x)
      if (n && scripts[Number(n) - 1]) ready = scripts[Number(n) - 1]
      else if (s) size = [Number(s[1]), Number(s[2])]
      else tag = x
    }
    return { name, path, ...(ready ? { ready } : {}), ...(size ? { size } : {}), ...(tag ? { tag } : {}) }
  })
  const shown = (name: string) => previews?.screens.find((s) => s.name === name)
  const repo = useContext(PictureRoot)
  const url = (path: string) => `/api/image?${new URLSearchParams({ repo: repo ?? '', path })}`
  const [zoom, setZoom] = useState<{ src: string; alt: string } | null>(null)
  const [picked, setPicked] = useState<string[]>(proposed.routes[0] ? [proposed.routes[0].name] : [])
  const toggle = (name: string) => setPicked((p) => p.includes(name) ? p.filter((n) => n !== name) : [...p, name])
  // Only names still on a line go: a renamed or deleted line drops its pick.
  const screens = picked.filter((n) => parsed.some((r) => r.name === n))
  const [depth, setDepth] = useState('polish')
  const valid = command.trim() && parsed.length && parsed.every((r) => r.name && r.path.startsWith('/') && !r.tag)
    && screens.length > 0
  return <div className={box}>
    <div className="font-heading text-[13px] font-semibold">고칠 화면 고르기</div>
    <p className="mt-1 text-muted-foreground">지금 모습 그대로 찍은 화면이다. 여러 개를 고를 수 있다 — 고른 화면들을 함께 검사하고,
      후보 하나가 고른 화면을 함께 고친다. 그림을 누르면 크게 보인다.</p>
    {previews?.fault && <p role="alert" className="mt-2 whitespace-pre-wrap break-words text-destructive">
      앱이 뜨지 않아 화면을 찍지 못했다 — {previews.fault}</p>}
    <div role="group" aria-label="고칠 화면" className="mt-3 grid grid-cols-[repeat(auto-fill,minmax(200px,1fr))] gap-3">
      {parsed.filter((r) => r.name).map((r) => {
        const p = shown(r.name)
        const on = screens.includes(r.name)
        // The card picks; its picture, a control of its own, zooms. A label would hand every click to the picture.
        return <div key={r.name} onClick={() => !working && toggle(r.name)} className={cn(
          'flex min-w-0 cursor-pointer flex-col overflow-hidden rounded-md border',
          on ? 'border-primary ring-1 ring-primary' : 'border-border hover:bg-secondary')}>
          <div className="flex h-36 items-start justify-center overflow-hidden bg-secondary">
            {p?.picture && repo ? <button type="button" title="크게 본다" aria-label={`${t(r.name)} 크게 보기`}
              className="block w-full cursor-zoom-in"
              onClick={(e) => { e.stopPropagation(); setZoom({ src: url(p.picture!), alt: t(r.name) }) }}>
              <img src={url(p.picture)} alt={t(r.name)} loading="lazy" className="w-full object-contain object-top" />
            </button>
              : <span className={cn('p-2 text-[11.5px]', p?.fault ? 'text-destructive' : 'text-faint')}>
                {p?.fault ? `찍지 못했다 — ${t(p.fault)}` : '아직 찍지 않았다'}</span>}
          </div>
          <label className="flex min-w-0 cursor-pointer items-center gap-2 px-2 py-1.5" onClick={(e) => e.stopPropagation()}>
            <input type="checkbox" value={r.name} checked={on} disabled={working} onChange={() => toggle(r.name)} />
            <span className="truncate" title={r.name}>{t(r.name)}</span>
            <span className="ml-auto shrink-0 font-mono text-[11px] text-faint">{r.size ? `${r.size[0]}×${r.size[1]}` : r.path}</span>
          </label>
          {!!p?.errors?.length && <p className="px-2 pb-1.5 text-[11px] text-wait break-words">
            {p.errors.map(t).join(' · ')}</p>}
        </div>
      })}
    </div>
    {zoom && <Zoom src={zoom.src} alt={zoom.alt} close={() => setZoom(null)} />}
    <p className="mt-2 text-faint">{proposed.seed
      ? <>앱이 뜰 때마다 <code>{proposed.seed}</code> 로 데이터를 채운다</>
      : '채울 데이터 파일이 없다 — 빈 상태로 찍힌다'}</p>
    <label className="mt-3 block">깊이 <select value={depth} onChange={(e) => setDepth(e.target.value)} disabled={working}
      className="rounded-md border border-input bg-background px-2 py-1 text-[12.5px]">
      {Object.entries(DEPTHS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></label>
    <details className="mt-3">
      <summary className="cursor-pointer text-muted-foreground">실행 명령과 화면 목록 고치기</summary>
    <label className="mt-3 block">실행 명령 <span className="text-faint">· PowerShell, 포트는 <code>$env:PORT</code></span>
      <input value={command} onChange={(e) => setCommand(e.target.value)} disabled={working}
        className="mt-1 w-full rounded-md border border-input bg-background p-2 font-mono text-[12.5px]" /></label>
    <label className="mt-3 block">화면 <span className="text-faint">· 한 줄에 하나, <code>이름 | 경로</code>, 준비 단계가 있으면
      <code>| 준비 N</code></span>
      <textarea value={routes} onChange={(e) => setRoutes(e.target.value)} disabled={working} rows={Math.max(3, parsed.length + 1)}
        className="mt-1 w-full resize-y rounded-md border border-input bg-background p-2 font-mono text-[12.5px]" /></label>
    {parsed.filter((r) => r.tag).map((r) => <p key={r.name} role="alert" className="mt-2 text-destructive">
      {r.name} — <code>{r.tag}</code> 는 아래 목록에 없는 준비 단계다</p>)}
    {scripts.map((s, i) => <div key={s} className="mt-2">
      <div className="text-faint">준비 {i + 1} — 찍기 전에 페이지에서 실행한다
        {!parsed.some((r) => r.ready === s) && ' (지금은 어느 화면에도 붙어 있지 않다)'}</div>
      <pre className="mt-1 max-h-40 overflow-auto rounded-md bg-secondary p-2 font-mono text-[11.5px]">{s}</pre>
    </div>)}
    {note && <p className="mt-2 text-wait">{note}</p>}
    </details>
    <div className="mt-3"><Btn tone="primary" disabled={working || !valid}
      onClick={() => onConfirm({ command: command.trim(), seed: proposed.seed ?? '', routes: parsed, note: proposed.note,
        screens, depth })}>
      {screens.length > 1 ? `화면 ${screens.length}개로 시작` : '이 화면으로 시작'}</Btn></div>
  </div>
}

const AXES: Record<string, string> = { hierarchy: '위계 — 무엇을 먼저 읽는가', layout: '배치 — 영역의 자리와 정렬',
  typography: '글꼴 체계 — 크기 단계, 굵기, 줄 간격', colour: '색 전략 — 면, 대비, 의미 있는 강조색 하나',
  density: '밀도 — 여백의 리듬과 묶음 사이 간격', decomposition: '구조 나누기 — 합치고, 나누고, 접는 부분' }

/** The preset step: the screen's six axes, the model's three first as its recommendation; one to three picked. */
function AxisPick({ candidates, korean, working, t, onPick }: {
  candidates: Candidates; korean: boolean; working: boolean; t: (s: string) => string
  onPick: (axes: string[]) => void
}) {
  const told = candidates.recommended ?? []
  const order = [...told.map((a) => a.axis), ...Object.keys(AXES).filter((k) => !told.some((a) => a.axis === k))]
  const [fault, setFault] = useState('')
  return <div className={box}>
    <div className="font-heading text-[13px] font-semibold">프리셋 고르기 · {namesOf(candidates).map(t).join(', ')}</div>
    <div className="mt-1 text-muted-foreground"><Said line={t(candidates.label ?? '')} more={[t(candidates.identity)]} /></div>
    <div className="mt-3"><Questions korean={korean} disabled={working} allowCustom={false} questions={[{
      header: '프리셋', multiSelect: true,
      question: '어느 방향으로 고칠까? 한~세 개를 고르면 고른 것마다 후보가 하나씩 만들어진다.',
      options: order.map((k) => {
        const rec = told.find((a) => a.axis === k)
        return { label: `${AXES[k].split(' — ')[0]}${rec ? ' (추천)' : ''}`,
          description: rec ? rec.label : AXES[k].split(' — ')[1] }
      }) }]}
      onSubmit={(_, picks) => {
        const axes = (picks[0] ?? []).map((i) => order[i])
        if (axes.length < 1 || axes.length > 3) setFault('한~세 개를 고른다')
        else { setFault(''); onPick(axes) }
      }} /></div>
    {fault && <p role="alert" className="mt-2 text-destructive">{fault}</p>}
  </div>
}

function ScreenReport({ screen, widths, t }: { screen: Screen; widths: number[]; t: (s: string) => string }) {
  const [width, setWidth] = useState(widths.includes(1440) ? 1440 : widths[0])
  const counts = (Object.keys(TIER) as Tier[]).map((tier) => [tier, screen.findings.filter((f) => f.tier === tier)] as const)
  return <section aria-label={`화면 ${screen.name}`}>
    <div className="flex flex-wrap items-baseline gap-2">
      <h3 className="font-heading text-[14px] font-semibold">{screen.name}</h3>
      <span className="font-mono text-faint">{screen.path}</span>
      <span className="ml-auto text-faint">{counts.map(([tier, list]) => `${TIER[tier].label} ${list.length}`).join(' · ')}</span>
    </div>
    <div role="tablist" aria-label="화면 폭" className="mt-2 flex flex-wrap gap-1">
      {widths.map((w) => <button key={w} type="button" role="tab" aria-selected={w === width} onClick={() => setWidth(w)}
        className={cn('rounded-md border px-2 py-1 font-mono text-[11.5px]',
          w === width ? 'border-primary bg-primary/10' : 'border-border hover:bg-secondary')}>{w}</button>)}
    </div>
    <div role="tabpanel">{screen.shots[String(width)] &&
      <Picture src={screen.shots[String(width)]} alt={`${screen.name} · ${width}px`} />}</div>
    <p className="mt-1 text-faint">지킬 것 · {Object.entries(screen.kept).map(([k, n]) => `${KEPT[k] ?? k} ${n}`).join(' · ')}</p>
    {counts.filter(([, list]) => list.length).map(([tier, list]) => <div key={tier} className="mt-3">
      <div className="font-heading text-[12px] font-semibold">{TIER[tier].label}
        <span className="font-normal text-faint"> · {TIER[tier].note}</span></div>
      <ul className="mt-1 space-y-1.5">{list.map((f, i) => <li key={i} className="break-words">
        <span className="text-faint">{SOURCE[f.source]}{f.name && ` · ${t(f.name)}`} · {f.widths.join(', ')}px</span>
        <Said line={t(f.label ?? '')} more={[t(f.what) + (f.where ? ` — ${f.where}` : ''),
          f.fix ? `고칠 방향: ${t(f.fix)}` : '']} />
      </li>)}</ul>
    </div>)}
  </section>
}
