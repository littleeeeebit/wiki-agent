export type LivePhaseKind = 'preparing' | 'queued' | 'starting' | 'executing' | 'closing'

export type LiveHolderSummary = {
  ticket?: number | null
  phase: string
  repo: string
  compute: string
}

export type LivePhase = {
  attempt: number
  generation: number
  phase: LivePhaseKind
  queue_seconds: number
  exec_seconds: number
  reason_code: string
  reason: string
  ahead: number
  holders: LiveHolderSummary[]
  at: number
}

export type ExternalAppGroup = {
  app_key: string
  display_name: string
  exe_name: string
  ram_gb: number
  vram_gb: number
  process_count: number
  pids: number[]
  titles: string[]
  protected: boolean
}

export type OptimizationChoice = {
  id: string
  title: string
  summary: string
  memory_saving: string
  quality_impact: string
  speed_impact: string
  sources: { title: string; url: string }[]
  agent_instruction: string
}

export type ResourceIncident = {
  id: string
  status: string
  repo: string
  sid: string
  kind: string
  workload: string
  resource_kind: 'ram' | 'vram'
  required_gb: number
  free_gb: number
  capacity_gb: number
  shortfall_gb: number
  external_reclaimable_gb: number
  exceeds_hardware: boolean
  apps: ExternalAppGroup[]
  auto_applied?: string[]
  choices?: OptimizationChoice[]
}

export type PagingStatus = {
  recommended: boolean
  commit_used_gb?: number | null
  commit_limit_gb?: number | null
  commit_pct?: number | null
  page_reads_per_sec?: number | null
  sustained_seconds?: number
  reason: string
}

export type SystemResourcesView = {
  load: {
    cpu?: number | null
    ram?: [number, number] | null
    gpus?: { uuid: string; name: string; used: number; total: number }[] | null
    at?: number
  }
  paging: PagingStatus
  grants: LiveHolderSummary[]
  incidents: ResourceIncident[]
}

export const PHASE_LABELS: Record<LivePhaseKind, string> = {
  preparing: '실행 준비 중',
  queued: '자원 대기 중',
  starting: '프로그램 시작 중',
  executing: '실행 중',
  closing: '마무리 중',
}

export const REASON_LABELS: Record<string, string> = {
  unknown_profile: 'GPU를 단독으로 사용할 차례를 기다리는 중',
  serial_wait: '단독 실행 작업이 끝나기를 기다리는 중',
  queue_order: '앞 작업이 시작되기를 기다리는 중',
  busy_device: '다른 GPU 작업이 끝나기를 기다리는 중',
  low_cpu: 'CPU 코어가 비기를 기다리는 중',
  low_ram: '남는 RAM 메모리를 기다리는 중',
  low_vram: '남는 GPU 메모리를 기다리는 중',
  shared_port: '같은 포트를 쓰는 작업이 끝나기를 기다리는 중',
  shared_data: '같은 데이터 폴더를 쓰는 작업이 끝나기를 기다리는 중',
  shared_desktop: '화면을 쓰는 다른 작업이 끝나기를 기다리는 중',
  pending_exit_proof: '앞 작업의 프로그램이 완전히 닫히기를 기다리는 중',
  starvation_reserved: '오래 기다린 앞 작업의 차례를 비워 두는 중',
  protocol_drain: '이전 버전 작업이 끝나기를 기다리는 중',
}

export function formatSeconds(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds))
  return whole < 60 ? `${whole}초` : `${Math.floor(whole / 60)}분 ${whole % 60}초`
}

export function formatHolders(holders: LiveHolderSummary[]): string {
  if (!holders.length) return ''
  return holders.map(h => `${h.repo || '다른 작업'}(${h.phase})`).join(', ')
}
