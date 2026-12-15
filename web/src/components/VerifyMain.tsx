import { useEffect, useState } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { get, json, post } from '@/lib/api'
import { leave } from '@/lib/leave'
import { Btn } from '@/components/Modal'

/** A maintenance fix tried in the main app (`tool/main/verify_main.py`). */
type Asked = { task: string; branch: string; commit: string; clone: string; at: number }
type Trial = { request?: Asked | null; verifying?: (Asked & { from: string }) | null }
/** Read in the main app: its own request and trial. Read in the maintenance app: where main stands. */
type MainState = Trial & { maintenance: boolean; failed?: string
  main?: (Trial & { head: string; branch: string }) | null }
type Verdict = { commit: string; verdict: '해결됨' | '안 됨'; note: string; at: number }
type TaskState = { maintenance: boolean; verdicts?: Verdict[]; request?: Asked; verifying?: Asked }

const WINDOW = '__TAURI_INTERNALS__' in window
const short = (sha: string) => sha.slice(0, 8)

/** Re-read every minute and whenever the window comes forward: the request comes from the other window. */
function useRead<T>(read: () => Promise<T>, deps: unknown[]): [T | null, (next: T) => void] {
  const [data, setData] = useState<T | null>(null)
  useEffect(() => {
    let alive = true
    const load = () => { read().then((found) => { if (alive) setData(found) }).catch(() => { /* stays as it was */ }) }
    load()
    const timer = setInterval(load, 60_000)
    window.addEventListener('focus', load)
    return () => { alive = false; clearInterval(timer); window.removeEventListener('focus', load) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)
  return [data, setData]
}

/** The update card's restart, once `leave` was asked before the checkout moved (`act`). */
async function restart(): Promise<string> {
  if (!WINDOW) return '창을 닫고 tool\\app.cmd 로 다시 여세요.'
  await invoke('restart')
  return ''
}

/** `/api/verify/main`, re-read every minute and on focus (null until read). */
export function useMainState(): MainState | null {
  return useRead(() => get('/api/verify/main').then((r) => json<MainState>(r, '메인 확인')), [])[0]
}

/** Whether this window is the maintenance app's (null until read). */
export function useMaintenance(): boolean | null {
  const data = useMainState()
  return data ? data.maintenance : null
}

/** The main app's card: a request from the maintenance app, or the fix it is running now. */
export function MainVerifyCard() {
  const [data, setData] = useRead(() => get('/api/verify/main').then((r) => json<MainState>(r, '메인 확인')), [])
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const [said, setSaid] = useState('')
  if (!data || data.maintenance || (!data.request && !data.verifying)) return null
  const act = async (url: string, body?: unknown, then = true) => {
    setBusy(true)
    setSaid('')
    try {
      // Asked before the checkout moves: a refusal leaves main where it was, never switched and not restarted.
      if (then && WINDOW && !await leave()) {
        setSaid('취소했습니다. 메인은 그대로입니다. 도는 작업이 끝나면 다시 누르세요.')
        return
      }
      const next = await post(url, body).then((r) => json<MainState>(r, '메인 확인'))
      setData({ ...next, maintenance: false })
      if (then) setSaid(next.failed ? `${next.failed} — 다시 시작하기 전에 확인하세요.` : await restart())
    } catch (err) {
      setSaid(String(err instanceof Error ? err.message : err))
    } finally {
      setBusy(false)
    }
  }
  const trying = data.verifying
  // Over every screen of the main window (the oneshot window too), top centre, so it is never scrolled away.
  return <div role="region" aria-label="메인 확인"
    className="fixed top-3 left-1/2 z-40 w-[min(34rem,calc(100vw-2rem))] -translate-x-1/2 max-h-[85dvh] overflow-auto rounded-[var(--ui-radius-md)] border border-wait/50 bg-card p-4 text-sm leading-relaxed shadow-lg">
    {trying ? <>
      <p className="font-heading text-[11px] font-semibold text-wait">검증 중 · {trying.task} <span className="font-mono">{short(trying.commit)}</span></p>
      <p className="mt-1 text-muted-foreground">유지보수 앱의 수정으로 돌고 있습니다. 문제가 풀렸는지 보고 판정하세요. 어느 쪽이든 main 으로 돌아갑니다.</p>
      <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} placeholder="안 됐다면 무엇이 그대로인지"
        className="mt-2 w-full rounded border border-border bg-background p-1.5 text-[12.5px]" />
      <div className="mt-1 flex gap-2">
        <Btn tone="primary" disabled={busy} onClick={() => void act('/api/verify/main/verdict', { verdict: '해결됨', note })}>해결됨</Btn>
        <Btn disabled={busy} onClick={() => void act('/api/verify/main/verdict', { verdict: '안 됨', note })}>안 됨</Btn>
      </div>
    </> : data.request && <>
      <p className="font-heading text-[11px] font-semibold text-wait">유지보수 앱의 확인 요청 · {data.request.task} <span className="font-mono">{short(data.request.commit)}</span></p>
      <p className="mt-1 text-muted-foreground">메인 체크아웃을 이 커밋으로 바꾸고 다시 시작합니다. 판정하면 main 으로 돌아옵니다.</p>
      <div className="mt-1 flex gap-2">
        <Btn tone="primary" disabled={busy} onClick={() => void act('/api/verify/main/start')}>확인 시작</Btn>
        <Btn disabled={busy} onClick={() => void act('/api/verify/main/cancel', undefined, false)}>거절</Btn>
      </div>
    </>}
    {said && <p role="status" className="mt-1 text-destructive">{said}</p>}
  </div>
}

/** On a maintenance task: ask the main app to try it, and the verdicts it gave. `approved`: the head the
 *  review allowed, which a problem fix's `해결됨` has to name before it merges. */
export function TaskVerify({ task, approved = null }: { task: string; approved?: string | null }) {
  const read = () => get(`/api/verify/task/${encodeURIComponent(task)}`).then((r) => json<TaskState>(r, '메인 확인'))
  const [data, setData] = useRead(read, [task])
  const [busy, setBusy] = useState(false)
  const [fault, setFault] = useState('')
  if (!data?.maintenance) return null
  const last = data.verdicts?.at(-1)
  const ask = async () => {
    setBusy(true)
    setFault('')
    try {
      await post(`/api/verify/task/${encodeURIComponent(task)}`).then((r) => json<Asked>(r, '메인 확인 요청'))
      setData(await read())
    } catch (err) {
      setFault(String(err instanceof Error ? err.message : err))
    } finally {
      setBusy(false)
    }
  }
  const all = data.verdicts ?? []
  return <div className="mt-2 text-sm">
    {data.verifying ? <p className="text-wait">메인 앱이 {short(data.verifying.commit)} 로 돌고 있습니다. 메인 창 위쪽 카드에서 판정하세요.</p>
      : data.request ? <p className="text-wait">메인 창 위쪽에 확인 요청({short(data.request.commit)})이 떠 있습니다. [확인 시작] 을 누르세요.</p>
      : <Btn tone="wait" disabled={busy} onClick={() => void ask()}>메인에서 확인</Btn>}
    {last && <p className={last.verdict === '해결됨' ? 'mt-1 text-st-ready' : 'mt-1 text-destructive'}>
      메인 판정 {last.verdict} · <span className="font-mono">{short(last.commit)}</span>
      {approved && last.commit !== approved && <span className="text-faint"> (리뷰가 허용한 {short(approved)} 과 다른 커밋)</span>}
      {last.note && ` — ${last.note}`}</p>}
    {all.length > 1 && <details className="mt-1 text-muted-foreground"><summary className="cursor-pointer">판정 기록 {all.length}건</summary>
      <ul className="mt-1 space-y-0.5">{all.slice().reverse().map((v) => <li key={v.at}>
        {new Date(v.at * 1000).toLocaleString()} · {v.verdict} · <span className="font-mono">{short(v.commit)}</span>{v.note && ` — ${v.note}`}</li>)}
      </ul></details>}
    {fault && <p role="alert" className="mt-1 text-destructive">{fault}</p>}
  </div>
}
