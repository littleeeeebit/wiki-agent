import { useEffect, useState } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { get, json, post } from '@/lib/api'
import { leave } from '@/lib/leave'
import { Btn } from '@/components/Modal'

/** A maintenance fix tried in the main app (`tool/main/verify_main.py`). */
type Asked = { task: string; branch: string; commit: string; clone: string; at: number }
type MainState = { maintenance: boolean; request?: Asked | null; verifying?: (Asked & { from: string }) | null; failed?: string }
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

/** The update card's restart: the page asks about running work, the shell runs the launcher. */
async function restart(): Promise<string> {
  if (!WINDOW) return '창을 닫고 tool\\app.cmd 로 다시 여세요.'
  if (!await leave()) return '다시 시작을 취소했습니다. 준비는 끝났으니 업데이트 카드나 이 카드에서 다시 시작하세요.'
  await invoke('restart')
  return ''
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
  return <div aria-label="메인 확인" className="shrink-0 border-t border-sidebar-border bg-wait/10 p-3 text-[12.5px] leading-relaxed">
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

/** On a maintenance task: ask the main app to try it, and the verdicts it gave. */
export function TaskVerify({ task }: { task: string }) {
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
  return <div className="mt-2 text-[12.5px]">
    {data.verifying ? <p className="text-wait">메인 앱이 {short(data.verifying.commit)} 로 돌고 있습니다. 메인 창에서 판정하세요.</p>
      : data.request ? <p className="text-wait">메인 창 왼쪽 아래에 확인 요청({short(data.request.commit)})이 떠 있습니다.</p>
      : <Btn disabled={busy} onClick={() => void ask()}>메인에서 확인</Btn>}
    {last && <p className={last.verdict === '해결됨' ? 'mt-1 text-st-ready' : 'mt-1 text-destructive'}>
      메인 판정 {last.verdict} · <span className="font-mono">{short(last.commit)}</span>{last.note && ` — ${last.note}`}</p>}
    {fault && <p role="alert" className="mt-1 text-destructive">{fault}</p>}
  </div>
}
