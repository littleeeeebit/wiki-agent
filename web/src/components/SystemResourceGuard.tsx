import { useEffect, useState } from 'react'
import { get, json, post } from '@/lib/api'
import { Btn, Modal } from '@/components/Modal'
import type {
  ExternalAppGroup,
  OptimizationChoice,
  PagingStatus,
  ResourceIncident,
  SystemResourcesView,
} from '@/lib/resourceLabels'

function PagingBanner({ paging, onDismiss }: { paging: PagingStatus; onDismiss: () => void }) {
  return (
    <div
      role="status"
      className="fixed inset-x-4 top-3 z-40 mx-auto flex max-w-3xl flex-wrap items-center justify-between gap-3 rounded-lg border border-wait bg-card px-4 py-3 text-[13px] shadow-lg"
    >
      <div className="space-y-0.5">
        <p className="font-semibold text-wait">PC 재시작 권장</p>
        <p>{paging.reason}</p>
        {paging.commit_pct != null && paging.page_reads_per_sec != null && (
          <p className="text-[12px] text-muted-foreground tabular-nums">
            커밋 메모리 {paging.commit_pct}% · 초당 디스크 읽기 {paging.page_reads_per_sec}회
          </p>
        )}
      </div>
      <Btn onClick={onDismiss}>나중에 보기</Btn>
    </div>
  )
}

function usageOf(app: ExternalAppGroup, kind: 'ram' | 'vram'): number {
  return kind === 'vram' ? app.vram_gb : app.ram_gb
}

function StillRunningConfirm({
  names, busy, onForce, onCancel,
}: { names: string[]; busy: boolean; onForce: () => void; onCancel: () => void }) {
  return (
    <div role="alert" className="rounded-md border border-destructive/50 bg-destructive/10 p-3 text-[13px] space-y-2">
      <p className="font-medium">5초가 지나도 닫히지 않은 앱이 있습니다: {names.join(', ')}</p>
      <p className="text-muted-foreground">저장하지 않은 내용이 사라질 수 있습니다. 강제로 종료할까요?</p>
      <div className="flex gap-2">
        <Btn tone="danger" disabled={busy} onClick={onForce}>강제 종료</Btn>
        <Btn disabled={busy} onClick={onCancel}>취소</Btn>
      </div>
    </div>
  )
}

function ReliefModal({
  incident, onRefresh, onClose, onResumed,
}: {
  incident: ResourceIncident
  onRefresh: () => void
  onClose: () => void
  onResumed: (msg: string) => void
}) {
  const [selected, setSelected] = useState<Set<string>>(() => new Set())
  const [busy, setBusy] = useState(false)
  const [stillRunning, setStillRunning] = useState<{ app_key: string; display_name: string }[]>([])
  const [notice, setNotice] = useState('')
  const unit = incident.resource_kind === 'vram' ? 'GPU 메모리' : 'RAM'
  const apps = incident.apps ?? []
  const selectedReclaim = apps
    .filter(a => selected.has(a.app_key) && !a.protected)
    .reduce((sum, a) => sum + usageOf(a, incident.resource_kind), 0)
  const remaining = Math.max(0, incident.shortfall_gb - selectedReclaim)
  const enough = selectedReclaim > 0 && remaining <= 0.05

  const toggle = (key: string) => {
    setSelected(prev => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  }

  const submitClose = async (force: boolean, keys?: string[]) => {
    const appKeys = keys ?? Array.from(selected)
    if (!appKeys.length) return
    setBusy(true)
    setNotice('')
    try {
      const res = await post('/api/system/resources/relief/close', { incident_id: incident.id, app_keys: appKeys, force })
        .then(r => json<{
          needs_force_confirm: boolean
          still_running: { app_key: string; display_name: string }[]
          resumed: boolean
          remaining_shortfall_gb: number
        }>(r, '앱 정리'))
      if (res.resumed) {
        onResumed(`${incident.workload} 작업을 자동으로 다시 시작했습니다.`)
        onRefresh()
        return
      }
      if (res.needs_force_confirm && res.still_running.length) {
        setStillRunning(res.still_running)
      } else {
        setStillRunning([])
        setNotice(`정리 완료 · 남은 부족량 약 ${res.remaining_shortfall_gb.toFixed(1)} GB`)
      }
      onRefresh()
    } catch (err) {
      setNotice(err instanceof Error ? err.message : '앱을 닫지 못했습니다.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal title={`${unit}가 부족해 작업이 멈췄습니다`} onClose={onClose} wide foot={
      <div className="flex flex-wrap items-center justify-between gap-2 w-full">
        <span className="text-[12px] text-muted-foreground tabular-nums">
          선택으로 확보 예상: <strong>{selectedReclaim.toFixed(1)} GB</strong> ·{' '}
          {enough ? <span className="text-st-ready font-semibold">충분히 확보됨 — 닫으면 자동 재개</span>
            : <>남은 부족량: <strong>{remaining.toFixed(1)} GB</strong></>}
        </span>
        <div className="flex gap-2">
          <Btn onClick={onClose}>닫기</Btn>
          <Btn tone="primary" disabled={busy || selected.size === 0} onClick={() => void submitClose(false)}>
            선택한 앱 안전하게 닫기
          </Btn>
        </div>
      </div>
    }>
      <div className="space-y-3 text-[13px]">
        <p>
          <strong>{incident.workload}</strong>에 필요한 {unit}는 약 <strong>{incident.required_gb.toFixed(1)} GB</strong>,
          지금 남는 공간은 <strong>{incident.free_gb.toFixed(1)} GB</strong> (부족량 약 <strong>{incident.shortfall_gb.toFixed(1)} GB</strong>)입니다.
        </p>
        {notice && <p role="status" className="text-wait">{notice}</p>}
        {stillRunning.length > 0 && (
          <StillRunningConfirm
            names={stillRunning.map(s => s.display_name)}
            busy={busy}
            onForce={() => void submitClose(true, stillRunning.map(s => s.app_key))}
            onCancel={() => setStillRunning([])}
          />
        )}
        <ul className="max-h-72 divide-y divide-border overflow-y-auto rounded-md border border-border">
          {apps.map(app => {
            const amount = usageOf(app, incident.resource_kind)
            const checked = selected.has(app.app_key)
            return (
              <li key={app.app_key} className="flex items-center justify-between gap-3 px-3 py-2">
                <label className="flex min-w-0 flex-1 cursor-pointer items-center gap-2.5">
                  <input
                    type="checkbox"
                    disabled={app.protected || busy}
                    checked={!app.protected && checked}
                    onChange={() => toggle(app.app_key)}
                  />
                  <span className="min-w-0">
                    <span className="block truncate font-medium">
                      {app.display_name}
                      {app.protected && <span className="ml-2 text-[11px] text-muted-foreground">보호됨 (종료 불가)</span>}
                    </span>
                    <span className="block truncate text-[11px] text-muted-foreground">
                      {app.exe_name} · 프로세스 {app.process_count}개
                    </span>
                  </span>
                </label>
                <span className="shrink-0 text-right tabular-nums text-[12px]">
                  <span className="block font-medium">{unit} {amount.toFixed(2)} GB</span>
                  <span className="block text-muted-foreground">
                    RAM {app.ram_gb.toFixed(1)} / GPU {app.vram_gb.toFixed(1)} GB
                  </span>
                </span>
              </li>
            )
          })}
        </ul>
      </div>
    </Modal>
  )
}

function OptimizeModal({
  incident, onRefresh, onClose, onResumed,
}: {
  incident: ResourceIncident
  onRefresh: () => void
  onClose: () => void
  onResumed: (msg: string) => void
}) {
  const [tips, setTips] = useState<string[]>(incident.auto_applied ?? [])
  const [choices, setChoices] = useState<OptimizationChoice[]>(incident.choices ?? [])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const search = async () => {
    setLoading(true)
    setError('')
    try {
      const res = await post(
        '/api/system/resources/optimize/search',
        { incident_id: incident.id, workload: incident.workload, resource_kind: incident.resource_kind },
      ).then(r => json<{ auto_applied: string[]; choices: OptimizationChoice[] }>(r, '해결 방법 검색'))
      setTips(res.auto_applied)
      setChoices(res.choices)
    } catch (err) {
      setError(err instanceof Error ? err.message : '해결 방법을 찾지 못했습니다.')
    } finally {
      setLoading(false)
    }
  }

  const choose = async (choiceId: string) => {
    setLoading(true)
    setError('')
    try {
      const res = await post(
        '/api/system/resources/optimize/choose',
        { incident_id: incident.id, choice_id: choiceId },
      ).then(r => json<{ choice: OptimizationChoice; resumed: boolean }>(r, '최적화 적용'))
      onResumed(`「${res.choice.title}」 방법을 적용하도록 ${incident.workload}에 전달했습니다.`)
      onRefresh()
    } catch (err) {
      setError(err instanceof Error ? err.message : '선택을 저장하지 못했습니다.')
    } finally {
      setLoading(false)
    }
  }

  return (
    <Modal title="이 PC 사양을 넘는 작업입니다" onClose={onClose} wide foot={
      <div className="flex justify-end gap-2 w-full">
        <Btn onClick={onClose}>닫기</Btn>
        {choices.length === 0 && (
          <Btn tone="primary" disabled={loading} onClick={() => void search()}>
            {loading ? '찾는 중...' : '웹에서 해결 방법 찾기'}
          </Btn>
        )}
      </div>
    }>
      <div className="space-y-3 text-[13px]">
        <p>
          <strong>{incident.workload}</strong>가 현재 PC의 물리 {incident.resource_kind === 'vram' ? 'GPU 메모리' : 'RAM'}
          ({incident.capacity_gb.toFixed(1)} GB) 한도를 넘습니다.
        </p>
        {tips.length > 0 && (
          <ul className="list-disc space-y-1 pl-5 text-muted-foreground">
            {tips.map((t, i) => <li key={i}>{t}</li>)}
          </ul>
        )}
        {error && <p role="alert" className="text-destructive">{error}</p>}
        <div className="grid gap-2 md:grid-cols-3">
          {choices.map(choice => (
            <article key={choice.id} className="flex flex-col justify-between gap-2 rounded-md border border-border p-3">
              <div className="space-y-1">
                <h4 className="font-semibold">{choice.title}</h4>
                <p className="text-muted-foreground">{choice.summary}</p>
                <p className="text-[12px]">절감: {choice.memory_saving}</p>
                <p className="text-[12px]">품질: {choice.quality_impact}</p>
                <p className="text-[12px]">속도: {choice.speed_impact}</p>
                {choice.sources.map(src => (
                  <a key={src.url} href={src.url} target="_blank" rel="noreferrer" className="block truncate text-[11px] underline text-muted-foreground">
                    {src.title || src.url}
                  </a>
                ))}
              </div>
              <Btn tone="primary" disabled={loading} onClick={() => void choose(choice.id)}>이 방법으로 진행</Btn>
            </article>
          ))}
        </div>
      </div>
    </Modal>
  )
}

export function SystemResourceGuard() {
  const [data, setData] = useState<SystemResourcesView | null>(null)
  const [toast, setToast] = useState('')
  const [dismissed, setDismissed] = useState<Set<string>>(() => new Set())

  const refresh = () => {
    void get('/api/system/resources')
      .then(r => json<SystemResourcesView>(r, '자원 상태'))
      .then(setData)
      .catch(() => { /* Startup or transient disconnect never throws a pageerror. */ })
  }

  useEffect(() => {
    refresh()
    const timer = setInterval(refresh, 5000)
    return () => clearInterval(timer)
  }, [])

  useEffect(() => {
    if (!toast) return
    const t = setTimeout(() => setToast(''), 5000)
    return () => clearTimeout(t)
  }, [toast])

  const dismissPaging = () => {
    void post('/api/system/resources/paging/dismiss', {})
      .then(() => setData(prev => prev ? { ...prev, paging: { ...prev.paging, recommended: false } } : prev))
      .catch(() => {})
  }

  const dismissIncident = (id: string) => {
    setDismissed(prev => new Set(prev).add(id))
    void post('/api/system/resources/relief/dismiss', { incident_id: id }).catch(() => {})
  }

  const active = data?.incidents?.find(item => item.status === 'open' && !dismissed.has(item.id)) ?? null
  return (
    <>
      {data?.paging?.recommended && <PagingBanner paging={data.paging} onDismiss={dismissPaging} />}
      {active && !active.exceeds_hardware && (
        <ReliefModal incident={active} onRefresh={refresh} onClose={() => dismissIncident(active.id)} onResumed={setToast} />
      )}
      {active && active.exceeds_hardware && (
        <OptimizeModal incident={active} onRefresh={refresh} onClose={() => dismissIncident(active.id)} onResumed={setToast} />
      )}
      {toast && (
        <div role="status" className="fixed bottom-5 left-1/2 z-50 -translate-x-1/2 rounded-md border border-st-ready bg-card px-4 py-2 text-[13px] shadow-lg">
          {toast}
        </div>
      )}
    </>
  )
}
