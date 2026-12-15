import { desktopHost } from '@/lib/host'
import { useEffect, useRef, useState } from 'react'
import { invoke } from '@tauri-apps/api/core'
import { listen } from '@tauri-apps/api/event'
import { get, json, post } from '@/lib/api'
import { leave } from '@/lib/leave'
import { Btn } from '@/components/Modal'
import { openPreferences } from '@/lib/desktop'

/** `origin/main` against the build this server loaded (`tool/main/update.py`). */
type UpdateState = { backend_changed?: boolean; state: 'current' | 'verifying' | 'unknown' | 'available' | 'ready'; running?: string; remote?: string
  target?: string; on_disk?: boolean; stale?: boolean; waiting_for_main?: number
  behind?: number; commits?: { sha: string; subject: string; at: string }[]; blocked?: string; error?: string; later?: string; packaged?: boolean
  /** The maintenance app: `remote` is the `main` commit the main app last started on, not origin/main's tip. */
  follows_main?: boolean }
const getUpdate = (query = '') => get('/api/update' + query).then((r) => json<UpdateState>(r, '업데이트 확인'))
const applyUpdate = () => post('/api/update').then((r) => json<UpdateState>(r, '업데이트'))
// Kept by the server: the app's page gets a new port, so new browser storage, every launch.
const putLater = (remote: string) => post('/api/update/later', { remote }).then((r) => json<UpdateState>(r, '나중에'))

/** In the app window the card restarts it; a browser tab can only say how. */
const WINDOW = desktopHost
const RESTART = navigator.userAgent.includes('Windows') ? 'tool\\app.cmd' : 'tool/app.command'

/** Orca's update card: quiet until there is something, never a dialog, and
 *  "나중에" hides only the version it was pressed for. */
export function UpdateCard({ folded }: { folded: boolean }) {
  const [data, setData] = useState<UpdateState | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    if (busy) return
    let alive = true
    let latest = 0
    const load = async (query = '') => {
      const ticket = ++latest
      try {
        const found = await getUpdate(query)
        if (alive && ticket === latest) setData(found)
        // A focus read may finish before the overlapping remote fetch.
        else if (alive && !query) void load('?local_only=true')
      } catch {
        if (alive && ticket === latest) setData((last) => ({ ...(last ?? { state: 'unknown' }), stale: true }))
      }
    }
    const focus = () => { void load('?local_only=true') }
    void load()
    window.addEventListener('focus', focus)
    const timer = setInterval(() => void load(), 600_000)
    return () => { alive = false; clearInterval(timer); window.removeEventListener('focus', focus) }
  }, [busy])
  if (data?.packaged) return WINDOW ? <InstalledUpdateCard /> : null
  if (!data) return null
  const warning = data.backend_changed && <p role="status" className="font-semibold text-wait">백엔드 코드 변경됨 · 재시작 필요</p>
  // The shell runs the launcher once the server is down (`restart` in main.rs).
  const restart = async () => {
    if (!await leave()) return
    setBusy(true)
    try {
      await invoke('restart')
    } catch (err) {
      setBusy(false)
      setError(String(err instanceof Error ? err.message : err))
    }
  }
  const restartAction = WINDOW
    ? <Btn tone="primary" disabled={busy} onClick={() => void restart()}>{busy ? '다시 시작하는 중…' : '다시 시작'}</Btn>
    : <p>창을 닫고 <code className="font-mono text-[12px]">{RESTART}</code> 로 다시 여세요.</p>
  const restartNotice = data.backend_changed && <>
    {warning}
    {restartAction}
    {error && <p role="alert" className="text-destructive">{error}</p>}
  </>
  if (data.stale) return <section aria-label="업데이트" className="rail-update shrink-0 border-t border-sidebar-border p-3 text-[12.5px]">
    {restartNotice}
    <p role="status">업데이트 확인 실패{data.behind != null && ` · 마지막 확인 기준 ${data.behind}개 커밋`}</p>
    <Btn disabled={busy} onClick={async () => {
      setBusy(true)
      try { setData(await getUpdate('?force=true')) } catch { /* Keep the retry available. */ }
      finally { setBusy(false) }
    }}>다시 확인</Btn>
  </section>
  if (data.state !== 'available' && data.state !== 'ready') return restartNotice
    ? <section aria-label="업데이트" className="rail-update shrink-0 border-t border-sidebar-border p-3 text-[12.5px]">{restartNotice}</section>
    : null
  if (data.state === 'available' && !data.backend_changed && data.later === data.remote) return null
  const ready = data.state === 'ready'
  const count = data.behind == null ? '업데이트' : `${data.behind}개 커밋`
  const summary = `${count} ${ready ? '준비됨 · 다시 시작' : data.on_disk ? '적용 준비 필요' : '업데이트 가능'}`
  // A failed preparation comes back as `data.error`, with the button kept for a retry.
  const update = async () => {
    setBusy(true)
    setError('')
    try {
      setData(await applyUpdate())
    } catch (err) {
      setError(String(err instanceof Error ? err.message : err))
    } finally {
      setBusy(false)
    }
  }
  return <div aria-label="업데이트" className="rail-update shrink-0 border-t border-sidebar-border p-3 text-[12.5px] leading-relaxed">
    {warning}
    <details key={String(folded)} name={folded ? 'rail-popover' : undefined} open={!folded && data.backend_changed}>
      <summary className="cursor-pointer font-heading text-[11px] font-semibold text-st-ready">
        {folded ? '업데이트' : summary}
      </summary>
      <div className="mt-2 space-y-2">
        {folded && <p>{summary}</p>}
        <p className="text-muted-foreground">실행 중 <code>{data.running}</code> → 적용 목표 <code>{data.target ?? data.remote}</code>
          {' '}({data.follows_main ? '메인 앱이 실행한 main' : data.target && data.target !== data.remote ? '현재 체크아웃' : 'origin/main'})</p>
        {!!data.waiting_for_main && <p>이후 {data.waiting_for_main}개 커밋은 메인 앱이 해당 버전으로 시작하면 받을 수 있습니다.</p>}
        {ready ? restartAction : <>
          <ul className="max-h-40 space-y-1 overflow-y-auto">
            {data.commits?.map((c) => <li key={c.sha} className="flex gap-2"><span className="shrink-0 font-mono text-[10.5px] text-muted-foreground">{c.sha}</span><span className="min-w-0">{c.subject}</span></li>)}
          </ul>
          {data.blocked && <p role="status" className="text-wait">{data.blocked}</p>}
          <div className="flex gap-2">
            <Btn tone="primary" disabled={busy || !!data.blocked} onClick={() => void update()}>{busy ? '받는 중…' : '업데이트'}</Btn>
            {!data.backend_changed && <Btn tone="ghost" disabled={busy} onClick={() => void putLater(data.remote ?? '').then(setData, (err) =>
              setError(String(err instanceof Error ? err.message : err)))}>나중에</Btn>}
          </div>
        </>}
        {(error || data.error) && <p role="alert" className="text-destructive">{error || data.error}</p>}
      </div>
    </details>
  </div>
}

type PackageUpdate = { packaged: boolean; current?: string; available: boolean; version?: string; notes?: string
  releases?: { version: string; notes: string; date?: string }[] }

export function UpdatesWindow() {
  return <InstalledUpdateCard windowed />
}

function InstalledUpdateCard({ windowed = false }: { windowed?: boolean }) {
  const [update, setUpdate] = useState<PackageUpdate | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [progress, setProgress] = useState('')
  const [prepared, setPrepared] = useState('')
  const [recovery, setRecovery] = useState<string | null>(null)
  const generation = useRef(0)
  const checking = useRef(0)
  const preparedRead = useRef(0)
  async function readPrepared(mine: number) {
    if (mine !== generation.current) return
    const ticket = ++preparedRead.current
    try {
      const value = await invoke<string | null>('package_prepared')
      if (mine === generation.current && ticket === preparedRead.current) {
        setPrepared(value ?? '')
        setProgress(value ? '다운로드와 서명 확인을 마쳤습니다.' : '')
      }
    } catch (err) {
      if (mine === generation.current && ticket === preparedRead.current) setError(`준비된 업데이트 확인 실패: ${String(err)}. 업데이트 창을 다시 여세요.`)
    }
  }
  useEffect(() => {
    const mine = ++generation.current
    let timer: ReturnType<typeof setTimeout>
    const load = async () => {
      const ticket = ++checking.current
      try {
        const value = await invoke<PackageUpdate>('package_update')
        if (mine === generation.current && ticket === checking.current) { setUpdate(value); setError('') }
      } catch (err) { if (mine === generation.current && ticket === checking.current) setError(`업데이트 확인 실패: ${String(err)}. 다시 확인하세요.`) }
      finally { if (mine === generation.current) timer = setTimeout(load, 3_600_000) }
    }
    void load()
    // Subscribe before the snapshot so verification finishing during registration cannot be missed.
    const preparedListening = listen('package-prepared', () => { void readPrepared(mine) })
    void preparedListening.then(() => {
      if (mine === generation.current) void readPrepared(mine)
    }).catch((err) => {
      if (mine === generation.current) setError(`준비된 업데이트 확인 실패: ${String(err)}. 업데이트 창을 다시 여세요.`)
    })
    void invoke<string | null>('package_recovery').then((value) => {
      if (mine === generation.current) setRecovery(value)
    }).catch(() => undefined)
    const listening = listen<{ received: number; total?: number }>('package-download', ({ payload }) => {
      if (mine === generation.current) setProgress(payload.total ? `${Math.round(payload.received / payload.total * 100)}%` : `${Math.round(payload.received / 1024 / 1024)} MB`)
    })
    return () => {
      generation.current = mine + 1; clearTimeout(timer)
      for (const pending of [listening, preparedListening]) void pending.then((unlisten) => unlisten(), () => undefined)
    }
  }, [])
  async function check() {
    const mine = generation.current
    setBusy(true); setError('')
    const ticket = ++checking.current
    try { const value = await invoke<PackageUpdate>('package_update'); if (mine === generation.current && ticket === checking.current) setUpdate(value) }
    catch (err) { if (mine === generation.current && ticket === checking.current) setError(`업데이트 확인 실패: ${String(err)}. 다시 확인하세요.`) }
    // An hourly read may supersede the result while this manual check still owns busy.
    finally { if (mine === generation.current) setBusy(false) }
  }
  async function download() {
    const mine = generation.current
    if (!update?.available || !update.version) return
    preparedRead.current++
    setBusy(true); setError(''); setProgress('다운로드 시작…')
    try {
      await invoke('package_prepare', { version: update.version })
    } catch (err) {
      if (mine === generation.current) { setProgress(''); setError(`다운로드 실패: ${String(err)}. 다시 받아 보세요.`) }
    } finally {
      if (mine === generation.current) { await readPrepared(mine); setBusy(false) }
    }
  }
  async function install() {
    const mine = generation.current
    setBusy(true); setError('')
    try {
      const terminals = await invoke<number>('package_terminals')
      if (mine !== generation.current || !await leave(false, { version: prepared, terminals }) || mine !== generation.current) return
      preparedRead.current++
      setPrepared(''); setProgress('Windows 설치 프로그램을 여는 중…')
      await invoke('package_install', { version: prepared })
    } catch (err) {
      if (mine === generation.current) { setProgress(''); setError(`설치를 시작하지 못했습니다: ${String(err)}. 아래 준비 상태를 확인한 뒤 다시 시도하세요.`) }
    }
    finally { if (mine === generation.current) { await readPrepared(mine); setBusy(false) } }
  }
  if (!windowed) return <section aria-label="설치 업데이트" className="rail-update shrink-0 border-t border-sidebar-border p-3 text-[12.5px]">
    <Btn onClick={() => void openPreferences('updates').catch((e) => setError(String(e)))}>{update?.available ? `새 버전 ${update.version}` : '업데이트 확인'}</Btn>
    {recovery && <p role="status" className="text-destructive">{recovery}</p>}
    {error && <p role="alert" className="text-destructive">{error}</p>}
  </section>
  const history = Array.isArray(update?.releases) ? update.releases.filter((r) => r && typeof r.version === 'string' && typeof r.notes === 'string').slice(0, 100) : []
  const releases = history.length ? history : update?.version ? [{ version: update.version, notes: update.notes || '이 버전의 변경 기록이 제공되지 않았다.' }] : []
  return <main className="preferences-window" aria-label="앱 업데이트">
    <header className="preferences-header"><div><h1>앱 업데이트</h1><p>설치 버전 {update?.current ?? '확인 중…'} · 게시 버전 {update?.version ?? '확인 중…'}</p></div>
      <Btn disabled={busy} onClick={() => void check()}>업데이트 확인</Btn></header>
    <div className="preferences-content">
      <section className="space-y-3 border-b border-border pb-4"><h2 className="font-heading text-[14px] font-semibold" role="status">
        {prepared ? `서명 확인을 마친 ${prepared} 버전을 설치할 수 있다` : !update ? (error ? '릴리스 정보를 확인할 수 없습니다' : '업데이트를 확인하는 중…') : !update.packaged ? '개발 실행에서는 소스 업데이트를 사용하세요'
          : update.available ? `새 버전 ${update.version}을 설치할 수 있다` : update.current === update.version ? '최신 버전을 사용하고 있다' : '게시된 새 업데이트가 없습니다'}</h2>
        <p className="text-muted-foreground">다운로드한 뒤 설치 시점을 선택하세요. 설치하면 모든 창이 닫힙니다. 저장한 설정과 기록은 유지됩니다.</p>
        {prepared && <Btn tone="primary" disabled={busy} onClick={() => void install()}>업데이트 설치</Btn>}
        {update?.available && update.version !== prepared && <Btn tone="primary" disabled={busy} onClick={() => void download()}>
          {prepared ? `새 버전 ${update.version} 다운로드` : '업데이트 다운로드'}
        </Btn>}
        {progress && <p role="status" className="tabular-nums">{progress}</p>}
        {recovery && <p role="status" className="text-destructive">{recovery}</p>}
        {error && <p role="alert" className="break-all text-destructive">{error}</p>}
      </section>
      <section aria-label="버전별 변경 기록">{releases.map((release) => <article className="release-entry" key={release.version}>
        <h2>v{release.version} {typeof release.date === 'string' && <time className="ml-2 font-mono text-[12px] font-normal text-muted-foreground">{release.date}</time>}</h2>
        <pre>{release.notes}</pre>
      </article>)}</section>
    </div>
  </main>
}
