import { useCallback, useEffect, useState } from 'react'
import { Btn, Modal } from '@/components/Modal'
import * as api from '@/lib/api'
import type { ConnectPlan, Hub, PowerShellStatus, Project } from '@/lib/api'
import { go } from '@/lib/mode'
import { PowerShell } from '@/components/PowerShell'
import { ReleaseButton } from '@/components/ReleaseCard'
import { HubMove, Rewire } from '@/components/Rewire'
import { remote } from '@/lib/mobile'
import { cn } from '@/lib/utils'

const DOT: Record<Project['state'], string> = { '연결 완료': 'bg-primary', 일부: 'bg-wait' }

const kilo = (n: number) => (n >= 1_000_000 ? `${(n / 1_000_000).toFixed(1)}M` : `${Math.round(n / 1000)}k`)
const minutes = (s: number) => `${Math.max(1, Math.round(s / 60))}분`

/** The middle pane's project list: the repositories connected to the wiki, wholly
 *  or in part, `[연결]` and `[다시 시험]`, and `[폴더 찾기]` to connect one from
 *  anywhere. The survey's own settings are the settings modal's. */
export function Projects({ current }: { current: string }) {
  const [rows, setRows] = useState<Project[]>([])
  const [fault, setFault] = useState('')
  const [working, setWorking] = useState('')
  const [asking, setAsking] = useState<{ name: string; plan: ConnectPlan } | null>(null)
  // Where no OS dialog opens here — a phone, a Python without Tk — the path is typed.
  const [typing, setTyping] = useState(remote)
  const [typed, setTyped] = useState('')
  const [powershell, setPowerShell] = useState<PowerShellStatus>()
  const [hub, setHub] = useState<Hub>()

  const read = useCallback(() => {
    api.getConnect()
      .then(({ rows, powershell, hub }) => { setRows(rows); setPowerShell(powershell); setHub(hub) })
      .catch((err) => setFault(String(err instanceof Error ? err.message : err)))
  }, [])

  // Read on focus — a handover left waiting is tried again by this read — and
  // whenever the server says a connection changed, which includes the wiring
  // it watches outside the app: the hub's branch and the hosts' user settings.
  useEffect(() => {
    read()
    window.addEventListener('focus', read)
    window.addEventListener('connect-changed', read)
    return () => {
      window.removeEventListener('focus', read)
      window.removeEventListener('connect-changed', read)
    }
  }, [read])

  async function act(key: string, fn: () => Promise<void>) {
    setFault('')
    setWorking(key)
    try {
      await fn()
    } catch (err) {
      setFault(String(err instanceof Error ? err.message : err))
    } finally {
      setWorking('')
      window.dispatchEvent(new Event('connect-changed'))
    }
  }

  async function start(name: string) {
    const plan = await api.connectPlan(name)
    if (!plan.hub.needed && !plan.survey) await api.connect(name, { hub: '', survey: false })
    else setAsking({ name, plan })
  }
  const begin = (name: string) => act(name, () => start(name))
  const find = () => act('folder', async () => {
    const path = await api.browseFolder()
    if (path === null) setTyping(true)
    else if (path) await start((await api.addFolder(path)).name)
  })
  const addTyped = () => act('folder', async () => {
    await start((await api.addFolder(typed.trim())).name)
    setTyped('')
  })

  const confirm = (survey: boolean) => {
    if (!asking) return
    const { name, plan } = asking
    setAsking(null)
    void act(name, () => api.connect(name, { hub: plan.hub.needed ? plan.hub.digest : '', survey }).then(() => {}))
  }

  const count = (s: Project['state']) => rows.filter((r) => r.state === s).length

  return (
    <section aria-label="모든 프로젝트" className="flex h-full min-h-0 flex-col">
      <h2>프로젝트 · 연결</h2>
      <div className="flex h-11 shrink-0 items-center gap-3 border-b border-border bg-card px-5 font-mono text-[10.5px] text-faint">
        <span>연결 완료 {count('연결 완료')}</span>
        <span>일부 {count('일부')}</span>
      </div>
      <div className="project-actions">
        <div><h3>Git 저장소 연결</h3>
        {typing ? (
          <form className="flex items-center gap-1.5" onSubmit={(e) => { e.preventDefault(); void addTyped() }}>
            <input aria-label="연결할 저장소 폴더 경로" placeholder="저장소 폴더 경로" value={typed}
              onChange={(e) => setTyped(e.target.value)}
              className="h-7 w-64 rounded-md border border-input bg-background px-2 font-mono text-[12px] text-foreground" />
            <Btn type="submit" disabled={!!working || !typed.trim()}>{working === 'folder' ? '연결하는 중…' : '연결'}</Btn>
          </form>
        ) : (
          <Btn className="font-sans" disabled={!!working} onClick={() => void find()}
            title="이 컴퓨터의 폴더 창에서 연결할 Git 저장소를 고른다">
            {working === 'folder' ? '폴더 고르는 중…' : '폴더 찾기'}
          </Btn>
        )}
        </div>
        <div><h3>원샷으로 시작</h3>
        <Btn className="font-sans" disabled={!!working} onClick={() => go('oneshot', 'new')}
          title="원샷 창에서 빈 폴더와 만들고 싶은 것 한두 문장으로 새 저장소를 시작한다">새 프로젝트</Btn></div>
      </div>
      <PowerShell status={powershell} read={read} disabled={!!working} />
      {hub && hub.branch !== 'main' && (
        <div role="status" className="border-b border-wait/30 bg-wait/10 px-5 py-2 text-[12.5px]">
          허브 체크아웃이 <span className="font-mono">{hub.branch || '분리된 HEAD'}</span> 에 있다. 아래의 연결 진단은
          그 브랜치의 코드로 읽은 것이라 틀릴 수 있다 — 허브를 main 으로 돌리면 바로 다시 읽는다.
        </div>
      )}
      {fault && (
        <div role="alert" className="whitespace-pre-wrap border-b border-destructive/30 bg-destructive/10 px-5 py-2 text-[12.5px] text-destructive">
          {fault}
        </div>
      )}
      <div className="flex items-center justify-between"><h3>모든 프로젝트</h3>
        <Rewire working={working} disabled={!!working || rows.length === 0} act={act} />
      </div>
      <ul className="projects-list min-h-0 flex-1 divide-y divide-border overflow-y-auto">
        {rows.map((r) => (
          <li key={r.id} className={cn('px-5 py-3 text-[12.5px]', r.id === current && 'bg-secondary/40')}>
            <div className="flex items-center gap-2">
              <span className={cn('size-2 shrink-0 rounded-full', DOT[r.state])} />
              <span className="min-w-0 truncate font-mono text-[12px]">{r.id}</span>
              <span className="shrink-0 text-muted-foreground">{r.state}</span>
              {r.probing && <span className="shrink-0 animate-pulse text-faint">시험 중…</span>}
              <span className="ml-auto flex shrink-0 gap-1.5">
                <Btn disabled={!!working || r.probing}
                  onClick={() => void act(`probe:${r.id}`, () => api.reprobe(r.id).then(() => {}))}
                  title="이 프로젝트에 연결한 CLI 중 설치된 도구의 실제 세션을 한 턴씩 돌린다. 도구마다 모델 한 턴의 비용이 든다">
                  다시 시험
                </Btn>
                <ReleaseButton name={r.id} disabled={!!working} />
                {r.state !== '연결 완료' && (
                  <Btn tone="primary" disabled={!!working || r.probing} onClick={() => void begin(r.id)}>
                    {working === r.id ? '연결하는 중…' : '연결'}
                  </Btn>
                )}
              </span>
            </div>
            {r.missing.length > 0 && (
              <ul className="mt-1.5 space-y-0.5 pl-4 text-[12.5px] text-muted-foreground">
                {r.missing.map((m) => <li key={m} className="whitespace-pre-wrap">· {m}</li>)}
              </ul>
            )}
            {r.notes.length > 0 && <div className="mt-1 pl-4 text-[12.5px] text-faint">{r.notes.join(' · ')}</div>}
            {r.survey?.state && (
              <div className="mt-1 pl-4 font-mono text-[10.5px] text-muted-foreground">
                조사 {r.survey.state}
                {r.survey.turns ? ` · 턴 ${r.survey.turn}/${r.survey.turns}` : ''}
                {r.survey.label ? ` · ${r.survey.label}` : ''}
                {r.survey.tokens !== undefined ? ` · ${kilo(r.survey.tokens)} 토큰` : ''}
                {r.survey.why ? ` · ${r.survey.why}에서 멈춤` : ''}
                {r.survey.reason ? ` · ${r.survey.reason}` : ''}
              </div>
            )}
          </li>
        ))}
      </ul>

      {asking && (
        <Modal wide title={`${asking.name} 연결`} onClose={() => setAsking(null)} foot={(
          <>
            <Btn onClick={() => setAsking(null)}>닫기</Btn>
            {asking.plan.survey && (
              <Btn disabled={!!asking.plan.hub.refused} onClick={() => confirm(false)}>조사 없이 연결</Btn>
            )}
            <Btn tone="primary" disabled={!!asking.plan.hub.refused} onClick={() => confirm(!!asking.plan.survey)}>
              {asking.plan.survey ? '확인 — 조사까지' : '확인'}
            </Btn>
          </>
        )}>
          <div>
            <p className="mb-3 text-muted-foreground">
              연결할 도구: {asking.plan.agents.map((agent) => agent === 'claude' ? 'Claude Code' : 'Codex').join(', ') || '설치된 도구 없음'}
            </p>
            <HubMove hub={asking.plan.hub} />
            {asking.plan.adapter && (
              <section className="mb-3">
                <div className="mb-1 font-heading text-[11px] font-semibold text-faint">원본 체크아웃에 쓰는 .wiki/adapter.toml</div>
                <ul className="font-mono text-[12px]">
                  {Object.entries(asking.plan.adapter).map(([k, v]) => <li key={k}>{k} = {v || <span className="text-wait">{k === 'gate_cmd' ? '필수 — 프로젝트 검사 명령' : '미설정 — 나중에 입력 가능'}</span>}</li>)}
                </ul>
              </section>
            )}
            {asking.plan.unwire.length > 0 && (
              <section className="mb-3">
                <div className="mb-1 font-heading text-[11px] font-semibold text-faint">프로젝트 훅 정리·보호 규칙 적용</div>
                <ul className="font-mono text-[12px]">{asking.plan.unwire.map((u) => <li key={u}>{u}</li>)}</ul>
              </section>
            )}
            {asking.plan.survey && (
              <section className="mb-3">
                <div className="mb-1 font-heading text-[11px] font-semibold text-faint">전수조사 견적</div>
                <p>
                  파일 {asking.plan.survey.files}개 · 코드 {kilo(asking.plan.survey.code)}B · 문서 {kilo(asking.plan.survey.docs)}B
                  · 커밋 {asking.plan.survey.commits} · 머지된 PR {asking.plan.survey.prs} · 모듈 {asking.plan.survey.modules} · 턴 {asking.plan.survey.turns}
                </p>
                <p className="mt-0.5">
                  예상 {kilo(asking.plan.survey.tokens)} 토큰, {minutes(asking.plan.survey.seconds)}
                  {' '}(한도 {kilo(asking.plan.survey.limit.tokens)} 토큰, {minutes(asking.plan.survey.limit.seconds)})
                </p>
                {asking.plan.survey.over && <p className="mt-0.5 text-muted-foreground">한도에서 멈춘다 — 모듈 페이지 일부만</p>}
              </section>
            )}
          </div>
        </Modal>
      )}

    </section>
  )
}
