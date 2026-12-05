import { useEffect, useState } from 'react'
import { Btn } from '@/components/Modal'
import { Picture } from '@/components/Picture'
import { CandidateList, CandidateStart, type Candidates } from '@/components/UiCandidates'
import * as api from '@/lib/api'
import { useOverlay } from '@/lib/overlay'
import { PictureRoot } from '@/lib/picture'
import { cn } from '@/lib/utils'

// `tool/main/ui_improve.py`: one diagnosis of one repository at one base commit.
type Tier = 'floor' | 'reflex' | 'finish'
type Finding = { source: 'detect' | 'page' | 'critic'; tier: Tier; what: string; widths: number[]
  rule?: string; name?: string; where?: string; fix?: string; screen?: string }
type Route = { name: string; path: string }
type Profile = { command: string; routes: Route[]; note: string }
type Screen = Route & { shots: Record<string, string>; findings: Finding[]; kept: Record<string, number> }
type Run = { id: string; state: 'running' | 'waiting' | 'stopped' | 'done'; phase: string; base?: string; branch?: string
  proposed?: Profile; profile?: Profile; screens?: Screen[]; live?: { phase: string }; candidates?: Candidates
  stale?: { tip: string; files: string[] }; task?: string
  stopped?: { reason: string; detail: string } | null }

const box = 'not-prose rounded-md border border-border bg-card p-3 text-[12.5px]'
const STATE: Record<string, string> = { running: '진행 중', waiting: '확인 대기', stopped: '멈춤', done: '완료' }
const PHASE: Record<string, string> = { base: '기준 커밋', profile: '화면 프로필 제안', confirm: '화면 프로필 확인',
  shoot: '촬영·검사', critique: '비평', identity: '정체성·축 고르기', build: '후보 만들기', done: '끝' }
const TIER: Record<Tier, { label: string; note: string }> = {
  floor: { label: '바닥 기준', note: '고치기 전에는 내보내지 않는다' },
  reflex: { label: '생성형 기본값', note: '근거를 남기면 둘 수 있다' },
  finish: { label: '마감', note: '보고만 한다' },
}
const SOURCE: Record<Finding['source'], string> = { detect: 'Impeccable', page: '화면 검사', critic: '비평' }
const KEPT: Record<string, string> = { links: '링크', fields: '입력칸', buttons: '버튼', testids: '테스트 id',
  headings: '제목', text: '글줄' }

/** The `[화면 개선]` focus's diagnosis: who comes here wants to see, per screen, what reads as generated or hard
 *  to read, with the shot and the reason, before anything is changed. Nothing here edits the project. */
export function UiSurvey({ repo, korean, busy }: { repo: string; korean: boolean; busy: boolean }) {
  const [runs, setRuns] = useState<Run[] | null>(null)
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
        <Btn tone="primary" disabled={busy || working || !runs || !!open}
          title={open ? '진행 중인 진단이 끝나거나 멈춘 뒤 시작한다' : '읽기 전용 — 화면 프로필 제안, 촬영, 검사, 비평'}
          onClick={() => void act('/api/ui/runs', { request_id: crypto.randomUUID() })}>화면 진단 시작</Btn>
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
  const originals = [...findings.flatMap((f) => [f.what, f.fix ?? '', f.name ?? '']), run.proposed?.note ?? '',
    run.candidates?.identity ?? '', ...items.flatMap((i) => [i.brief, i.summary ?? '',
      ...(i.rounds ?? []).map((r) => r.summary), ...(i.variants?.items ?? []).map((v) => v.summary)])]
  const chosen = run.screens?.find((s) => s.name === run.candidates?.screen)
  const translated = useOverlay(originals, korean)
  const overlay = new Map(originals.map((text, i) => [text, translated[i]]))
  const t = (text: string) => overlay.get(text) ?? text
  return <section aria-label="화면 진단" className="space-y-3">
    <div className={box}>
      <div className="flex flex-wrap items-center gap-2 font-heading text-[13px] font-semibold">
        <span role="status">{STATE[run.state] ?? run.state}{run.state !== 'done' && ` · ${PHASE[run.phase] ?? run.phase}`}
          {run.state === 'running' && run.live?.phase && <span className="font-normal text-muted-foreground"> · {run.live.phase}</span>}</span>
        <span className="ml-auto font-mono text-[10.5px] font-normal text-muted-foreground">{run.id}</span>
      </div>
      <div className="mt-2 flex flex-wrap gap-2">
        {(run.state === 'running' || run.state === 'waiting') &&
          <Btn disabled={working} onClick={() => void onAct(`/api/ui/runs/${run.id}/cancel`)}>멈추기</Btn>}
        {run.state === 'stopped' && run.phase in PHASE && run.phase !== 'confirm' && run.phase !== 'done' &&
          <Btn disabled={working} onClick={() => void onAct(`/api/ui/runs/${run.id}/resume`)}>재개</Btn>}
      </div>
      {run.state === 'stopped' && run.stopped && <Stopped text={run.stopped.detail || run.stopped.reason} />}
      {run.base && <p className="mt-2 text-faint">기준 커밋 <span className="font-mono">{run.base.slice(0, 12)}</span>
        {run.branch && ` · ${run.branch}`}</p>}
    </div>
    {run.state === 'waiting' && run.phase === 'confirm' && run.proposed &&
      <ProfileForm proposed={run.proposed} note={t(run.proposed.note)} working={working}
        onConfirm={(profile) => void onAct(`/api/ui/runs/${run.id}/profile`, profile, 'PUT')} />}
    {run.state === 'done' && !run.candidates && !!run.screens?.length &&
      <CandidateStart screens={run.screens} runId={run.id} working={working} onAct={onAct} />}
    {run.candidates && chosen && <CandidateList runId={run.id} done={run.state === 'done'} candidates={run.candidates}
      screen={chosen} widths={widths} working={working} onAct={onAct} t={t} korean={korean} stale={run.stale}
      task={run.task} />}
    {(run.screens ?? []).map((s) => <ScreenReport key={s.path} screen={s} widths={widths} t={t} />)}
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
function ProfileForm({ proposed, note, working, onConfirm }: {
  proposed: Profile; note: string; working: boolean; onConfirm: (p: Profile) => void
}) {
  const [command, setCommand] = useState(proposed.command)
  const [routes, setRoutes] = useState(proposed.routes.map((r) => `${r.name} | ${r.path}`).join('\n'))
  const parsed = routes.split('\n').map((l) => l.trim()).filter(Boolean).map((l) => {
    const at = l.lastIndexOf('|')
    return { name: l.slice(0, at).trim(), path: l.slice(at + 1).trim() }
  })
  const valid = command.trim() && parsed.length && parsed.every((r) => r.name && r.path.startsWith('/'))
  return <div className={box}>
    <div className="font-heading text-[13px] font-semibold">화면 프로필 확인</div>
    <p className="mt-1 text-muted-foreground">앱을 띄울 명령과 찍을 화면이다. 고친 뒤 확인하면 그대로 촬영한다.</p>
    <label className="mt-3 block">실행 명령 <span className="text-faint">· PowerShell, 포트는 <code>$env:PORT</code></span>
      <input value={command} onChange={(e) => setCommand(e.target.value)} disabled={working}
        className="mt-1 w-full rounded-md border border-input bg-background p-2 font-mono text-[12.5px]" /></label>
    <label className="mt-3 block">화면 <span className="text-faint">· 한 줄에 하나, <code>이름 | 경로</code></span>
      <textarea value={routes} onChange={(e) => setRoutes(e.target.value)} disabled={working} rows={Math.max(3, parsed.length + 1)}
        className="mt-1 w-full resize-y rounded-md border border-input bg-background p-2 font-mono text-[12.5px]" /></label>
    {note && <p className="mt-2 text-wait">{note}</p>}
    <div className="mt-3"><Btn tone="primary" disabled={working || !valid}
      onClick={() => onConfirm({ command: command.trim(), routes: parsed, note: proposed.note })}>확인하고 촬영</Btn></div>
  </div>
}

function ScreenReport({ screen, widths, t }: { screen: Screen; widths: number[]; t: (s: string) => string }) {
  const [width, setWidth] = useState(widths.includes(1440) ? 1440 : widths[0])
  const counts = (Object.keys(TIER) as Tier[]).map((tier) => [tier, screen.findings.filter((f) => f.tier === tier)] as const)
  return <section aria-label={`화면 ${screen.name}`} className={box}>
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
        <div>{t(f.what)}{f.where && <span className="font-mono text-[11.5px] text-muted-foreground"> — {f.where}</span>}</div>
        {f.fix && <div className="text-muted-foreground">고칠 방향: {t(f.fix)}</div>}
      </li>)}</ul>
    </div>)}
  </section>
}
