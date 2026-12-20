import { useEffect, useState } from 'react'
import { get, json, post } from '@/lib/api'
import { Btn } from '@/components/Modal'

type MainState = {
  maintenance: boolean
  main?: { head: string; branch: string } | null
  verifying?: { task: string } | null
  failed?: string
}

function useStatus() {
  const [data, setData] = useState<MainState | null>(null)
  useEffect(() => {
    let alive = true
    const load = () => { get('/api/verify/main').then((r) => json<MainState>(r, '메인 상태')).then((found) => { if (alive) setData(found) }).catch(() => { /* stays as it was */ }) }
    load()
    const timer = setInterval(load, 60_000)
    window.addEventListener('focus', load)
    return () => { alive = false; clearInterval(timer); window.removeEventListener('focus', load) }
  }, [])
  return [data, setData] as const
}

export function useMainState() {
  return useStatus()[0]
}

/** Whether this window is the maintenance app's (null until read). */
export function useMaintenance(): boolean | null {
  const data = useMainState()
  return data ? data.maintenance : null
}

export function LegacyTrialRecovery() {
  const [data, setData] = useStatus()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  if (data?.maintenance || (!data?.verifying && !error)) return null
  async function restore() {
    setBusy(true)
    try {
      const result = await post('/api/verify/main/restore').then((r) => json<MainState>(r, '메인 복구'))
      setData(result)
      setError(result.failed ?? '')
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }
  return <div role="status" className="fixed top-2 left-1/2 z-50 -translate-x-1/2 rounded-lg border bg-card p-3">
    {data?.verifying && <Btn disabled={busy} onClick={() => void restore()}>이전 검증 종료 · main으로 복귀</Btn>}
    {error && <p>{error}</p>}
  </div>
}
