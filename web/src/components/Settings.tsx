import { Bell, Folder, MessageSquare, Monitor, RefreshCw, ShieldCheck, SlidersHorizontal, Smartphone } from 'lucide-react'
import { useCallback, useEffect, useRef, useState } from 'react'
import type { Dispatch, SetStateAction } from 'react'
import { Btn } from '@/components/Modal'
import { Part, Row } from '@/components/SettingsParts'
import { SetupPanel } from '@/components/Onboarding'
import { DeepSearchRows } from '@/components/DeepSearchSettings'
import { openPreferences, settingsChanged } from '@/lib/desktop'
import { remote } from '@/lib/mobile'
import { MobileSettings } from '@/components/MobileAccess'
import * as api from '@/lib/api'
import { FAMILY } from '@/lib/run'
import { notify, requestNotifications } from '@/lib/notifications'
import type { Hub, Jev, JevLimits, JevMode, LoopSettings, Options, Probe, SurveySettings, Switch } from '@/lib/api'

type Props = {
  sw: Switch | null
  theme: 'dark' | 'light'
  options: Options | null
  loop: LoopSettings | null
  onSwitch: (mode: api.TranslationMode) => void
  onTheme: (theme: 'dark' | 'light') => void
  onLoop: (s: LoopSettings) => Promise<void>
  onClose: () => void
}

const field = 'h-7 rounded-md border border-input bg-background px-2 font-mono text-[12px]'

export function Settings({ sw, theme, options, loop, onSwitch, onTheme, onLoop, onClose }: Props) {
  const generation = useRef(0)
  const [section, setSection] = useState(remote ? 'mobile' : 'accounts')
  const [survey, setSurvey] = useState<SurveySettings | null>(null)
  const [savedSurvey, setSavedSurvey] = useState<SurveySettings | null>(null)
  const [structure, setStructure] = useState<api.StructureSettings | null>(null)
  const [savedStructure, setSavedStructure] = useState<api.StructureSettings | null>(null)
  const [research, setResearch] = useState<api.ResearchSettings | null>(null)
  const [savedResearch, setSavedResearch] = useState<api.ResearchSettings | null>(null)
  const [net, setNet] = useState<api.NetSettings | null>(null)
  const [savedNet, setSavedNet] = useState<api.NetSettings | null>(null)
  const [sound, setSound] = useState<api.MeasureSettings | null>(null)
  const [savedSound, setSavedSound] = useState<api.MeasureSettings | null>(null)
  const [astra, setAstra] = useState<api.AstraSettings | null>(null)
  const [savedAstra, setSavedAstra] = useState<api.AstraSettings | null>(null)
  const [status, setStatus] = useState<(api.AstraStatus & { expired?: boolean }) | null>(null)
  const [hub, setHub] = useState<Hub | null>(null)
  const [rounds, setRounds] = useState(0)
  const [seats, setSeats] = useState(0)
  const [working, setWorking] = useState('')
  const [fault, setFault] = useState('')
  const [notification, setNotification] = useState('')

  useEffect(() => {
    const mine = ++generation.current
    api.getConnect()
      .then(({ settings, hub }) => {
        if (mine !== generation.current) return
        setSurvey(settings)
        setSavedSurvey(settings)
        setHub(hub)
      })
      .catch((err) => { if (mine === generation.current) setFault(String(err)) })
    api.getStructureSettings()
      .then((s) => { if (mine === generation.current) { setStructure(s); setSavedStructure(s) } })
      .catch((err) => { if (mine === generation.current) setFault(String(err)) })
    api.getResearchSettings()
      .then((s) => { if (mine === generation.current) { setResearch(s); setSavedResearch(s) } })
      .catch((err) => { if (mine === generation.current) setFault(String(err)) })
    api.getNetSettings()
      .then((s) => { if (mine === generation.current) { setNet(s); setSavedNet(s) } })
      .catch((err) => { if (mine === generation.current) setFault(String(err)) })
    api.getMeasureSettings()
      .then((s) => { if (mine === generation.current) { setSound(s); setSavedSound(s) } })
      .catch((err) => { if (mine === generation.current) setFault(String(err)) })
    api.getAstraSettings()
      .then((s) => { if (mine === generation.current) { setAstra(s); setSavedAstra(s) } })
      .catch((err) => { if (mine === generation.current) setFault(String(err)) })
    return () => { generation.current = mine + 1 }
  }, [])
  useEffect(() => {
    if (section !== 'general' || working === 'astra') return
    let live = true, timer = 0
    const read = () => void api.getAstraStatus()
      .then((s) => { if (live) setStatus({ ...s, expired: s.expires_at <= Date.now() / 1000 }) })
      .catch((err) => { if (live) setFault(String(err)) })
      .finally(() => { if (live) timer = window.setTimeout(read, 5000) })
    read()
    return () => { live = false; window.clearTimeout(timer) }
  }, [section, working])
  // The server checks the wiring in the background (`wiring.hub_seen`): while it does, the hub line reads again
  // 3 s after the last read settled, a failed one included, until a read says the check is over. One read at a
  // time: the listing also walks a waiting adapter handover, and an older answer never replaces a newer one.
  const checking = !!hub?.checking
  useEffect(() => {
    if (!checking) return
    const mine = generation.current
    let live = true, timer = 0
    const next = () => { timer = window.setTimeout(() => {
      void api.getConnect().then(({ hub: read }) => { if (live && mine === generation.current) setHub(read) })
        .catch(() => {}).finally(() => { if (live) next() })
    }, 3000) }
    next()
    return () => { live = false; window.clearTimeout(timer) }
  }, [checking])

  useEffect(() => {
    if (!loop) return
    setRounds(loop.rounds)
    setSeats(loop.concurrent)
  }, [loop])

  async function act(key: string, fn: () => Promise<void>) {
    const mine = generation.current
    setFault('')
    setWorking(key)
    try {
      await fn()
    } catch (err) {
      if (mine === generation.current) setFault(String(err))
    } finally {
      if (mine === generation.current) setWorking('')
    }
  }

  const loopEdited = !!loop && (rounds !== loop.rounds || seats !== loop.concurrent)
  const surveyEdited = JSON.stringify(survey) !== JSON.stringify(savedSurvey)
  const structureEdited = JSON.stringify(structure) !== JSON.stringify(savedStructure)
  const researchEdited = JSON.stringify(research) !== JSON.stringify(savedResearch)
  const [jevSave, setJevSave] = useState<(() => Promise<void>) | null>(null)
  const [deepSave, setDeepSave] = useState<(() => Promise<void>) | null>(null)
  const netEdited = JSON.stringify(net) !== JSON.stringify(savedNet)
  const soundEdited = JSON.stringify(sound) !== JSON.stringify(savedSound)
  const astraEdited = JSON.stringify(astra) !== JSON.stringify(savedAstra)
  const edited = loopEdited || surveyEdited || structureEdited || researchEdited || netEdited || soundEdited || astraEdited || !!jevSave || !!deepSave
  const save = () => act('save', async () => {
    const mine = generation.current
    if (survey && surveyEdited) {
      const saved = await api.setSurveySettings(survey)
      if (mine !== generation.current) return
      setSurvey(saved); setSavedSurvey(saved)
    }
    if (loop && loopEdited) await onLoop({ ...loop, rounds, concurrent: seats })
    if (structure && structureEdited) {
      const saved = await api.setStructureSettings(structure)
      if (mine !== generation.current) return
      setStructure(saved); setSavedStructure(saved)
    }
    if (research && researchEdited) {
      const saved = await api.setResearchSettings(research)
      if (mine !== generation.current) return
      setResearch(saved); setSavedResearch(saved)
    }
    if (net && netEdited) {   // an empty, fractional or out-of-range field is refused, never saved as 0
      const n = net.download_mbps
      if (!Number.isInteger(n) || n < 0 || n > 100000) throw new Error('내려받기 속도 상한은 0–100000 사이의 정수다 (0 은 제한 없음)')
      const saved = await api.setNetSettings(net)
      if (mine !== generation.current) return
      setNet(saved); setSavedNet(saved)
    }
    if (sound && soundEdited) {
      const saved = await api.setMeasureSettings(sound)
      if (mine !== generation.current) return
      setSound(saved); setSavedSound(saved)
    }
    if (astra && astraEdited) {
      const n = astra.max_codex_concurrent
      if (!Number.isInteger(n) || n < 1 || n > 10) throw new Error('Codex 동시 실행 수는 1~10 사이의 정수로 입력하세요.')
      const saved = await api.setAstraSettings(astra)
      if (mine !== generation.current) return
      setAstra(saved); setSavedAstra(saved)
    }
    await jevSave?.()
    await deepSave?.()
    settingsChanged()
  })
  const usage = sw?.usage
  const probeTimes = [
    status?.checked_at ? `마지막 검사 ${new Date(status.checked_at * 1000).toLocaleString()}` : '',
    status && status.next_probe_at > 0 && status.status.startsWith('degraded_')
      ? `다음 재검사 ${new Date(status.next_probe_at * 1000).toLocaleString()}` : '',
  ].filter(Boolean).join(' · ')
  const models = options?.models.filter((m) => m.id) ?? []
  const efforts = (id: string) => options?.models.find((m) => m.id === id)?.efforts ?? options?.efforts ?? []
  const effortPicker =(id: string, value: string, set: (v: string) => void) => (
    <select value={value} aria-label="추론 강도" onChange={(e) => set(e.target.value)} className={`${field} w-24 font-sans`}>
      {!efforts(id).some((e) => e.id === value) && <option value={value}>{value}</option>}
      {efforts(id).map((e) => <option key={e.id} value={e.id}>{e.label}</option>)}
    </select>
  )

  const icons = { accounts: Monitor, general: Bell, connection: Folder, jev: MessageSquare, review: ShieldCheck, mobile: Smartphone }
  const sections = { accounts: '계정 및 PC 준비', general: '일반 및 알림', connection: '프로젝트 연결', jev: '질문 · 분류 모델', review: '리뷰', mobile: '휴대폰 연결' }
  return (
    <main data-ui-shell="settings" className="preferences-window" aria-label="설정">
      <header className="preferences-header"><div><h1><SlidersHorizontal size={20} />설정</h1></div><h2>{sections[section as keyof typeof sections]}</h2><Btn onClick={onClose}>닫기</Btn></header>
      <div className="preferences-body"><nav className="preferences-nav" aria-label="설정 분류">
        {Object.entries(sections).filter(([id]) => !remote || id !== 'accounts').map(([id, label]) => {
          const Icon = icons[id as keyof typeof icons]
          return <button key={id} aria-current={section === id ? 'page' : undefined} onClick={() => setSection(id)}><Icon size={18} />{label}</button>
        })}
        {!remote && <button onClick={() => void openPreferences('updates').catch((e) => setFault(String(e)))}><RefreshCw size={18} />앱 업데이트 ↗</button>}
      </nav><div className="preferences-content">
        {!remote && <div hidden={section !== 'accounts'}><SetupPanel /></div>}
        <div hidden={section !== 'general'} className="general-settings">
        <Part title="일반">
          <Row label="한국어 번역" note={usage ? `이번 달 ${usage.usd == null ? '?' : `$${usage.usd.toFixed(2)}`} / ${usage.limit == null ? '한도 설정 오류 — 새 번역 중지' : usage.limit ? `$${usage.limit}` : '한도 없음'}` : undefined}>
            <select aria-label="한국어 번역 모드" className={`${field} font-sans`}
              value={sw?.mode ?? (sw?.translate ? 'full' : 'off')} disabled={!sw}
              onChange={(e) => onSwitch(e.target.value as api.TranslationMode)}>
              <option value="off">끄기</option>
              <option value="full">전체 활성화</option>
              <option value="partial">일부 활성화</option>
            </select>
          </Row>
          <Row label="어두운 화면" note="이 기계에만 기억한다">
            <input type="checkbox" role="switch" className="size-4 accent-primary" checked={theme === 'dark'}
              onChange={(e) => onTheme(e.target.checked ? 'dark' : 'light')} />
          </Row>
        </Part>
        <Part title="알림">
          <Row label="질문 · 완료 · 실패" note="연결된 앱의 시스템 알림으로 받는다">
            <Btn onClick={() => act('notifications', async () => {
              const granted = await requestNotifications()
              setNotification(granted ? '알림 허용됨' : '시스템 설정에서 알림을 허용해라')
              if (granted) await notify('wiki-agent 알림 확인', '질문, 완료와 실패 알림을 받을 수 있다.')
            })}>알림 확인</Btn>
          </Row>
          {notification && <p role="status">{notification}</p>}
        </Part>
        {net && <Part title="네트워크">
          <Row label="내려받기 속도 상한 (Mbps)" note="wiki-agent와 에이전트의 합산 속도입니다. 0을 입력하면 제한이 없습니다.">
            <input type="number" min={0} max={100000} step={1} aria-label="내려받기 속도 상한" className={`${field} w-20`}
              value={Number.isNaN(net.download_mbps) ? '' : net.download_mbps}
              onChange={(e) => setNet({ download_mbps: e.target.value === '' ? NaN : Number(e.target.value) })} />
          </Row>
        </Part>}
        {astra && <Part title="GPT-6.3 Astra 보호">
          <Row label="보호 활성화" note="무음 오디오 입력이 가능한지 확인합니다. 검사 요청에도 구독 사용량이 들 수 있습니다.">
            <input type="checkbox" role="switch" aria-label="Astra 보호 활성화" className="size-4 accent-primary"
              checked={astra.enabled} onChange={(e) => setAstra({ ...astra, enabled: e.target.checked })} />
          </Row>
          <Row label="검사 실패 시">
            <select aria-label="Astra 대응 모드" className={`${field} font-sans`} value={astra.mode}
              onChange={(e) => setAstra({ ...astra, mode: e.target.value as api.AstraSettings['mode'] })}>
              <option value="wait">3분 간격 오디오 검사 후 자동 재개</option>
              <option value="fallback">설정된 대체 모델로 자동 전환</option>
            </select>
          </Row>
          {astra.mode === 'fallback' && <Row label="대체 모델" note="선택한 모델을 사용할 수 없으면 복구까지 대기합니다.">
            <span className="flex gap-1.5">
              <select aria-label="Astra 대체 모델" className={`${field} w-36 font-sans`} value={astra.fallback_model}
                onChange={(e) => setAstra({ ...astra, fallback_model: e.target.value, fallback_effort: '' })}>
                <option value="">선택 안 함</option>
                {astra.fallback_model && !models.some((m) => m.id === astra.fallback_model) &&
                  <option value={astra.fallback_model}>{astra.fallback_model}</option>}
                {models.filter((m) => m.id !== 'codex:gpt-6.3-astra').map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
              </select>
              {astra.fallback_model && effortPicker(astra.fallback_model, astra.fallback_effort,
                (v) => setAstra({ ...astra, fallback_effort: v }))}
            </span>
          </Row>}
          <Row label="Codex 최대 동시 실행 수">
            <input type="number" min={1} max={10} step={1} aria-label="Codex 최대 동시 실행 수" className={`${field} w-20`}
              value={Number.isNaN(astra.max_codex_concurrent) ? '' : astra.max_codex_concurrent}
              onChange={(e) => setAstra({ ...astra, max_codex_concurrent: e.target.value === '' ? NaN : Number(e.target.value) })} />
          </Row>
          <Row label={working === 'astra' || status?.probe_in_flight ? '검사 중…' : !status ? '상태 확인 중' :
            { unchecked: '검사 전', healthy: status.expired ? '검사 만료' : '정상',
              degraded_luna: '5.6 Luna 우회 의심 · 오디오 미지원', degraded_unverified: '검증 실패' }[status.status]}
            note={probeTimes}>
            <Btn disabled={!!working} onClick={() => act('astra', async () => setStatus(await api.probeAstra()))}>지금 다시 검사</Btn>
          </Row>
        </Part>}
        {sound && <Part title="실측">
          <Row label="실측 프로그램 소리 끄기" note="자동 실측 중에도 내 화면에 프로그램 창이 열립니다. 직접 실측할 때는 항상 소리가 납니다.">
            <input type="checkbox" role="switch" aria-label="실측 프로그램 소리 끄기" className="size-4 accent-primary"
              checked={sound.muted} onChange={(e) => setSound({ muted: e.target.checked })} />
          </Row>
        </Part>}
        </div>
        <div hidden={section !== 'mobile'}><MobileSettings /></div>
        <div hidden={section !== 'connection'}>
        <Part title="연결">
          <Row label="허브" note={hub ? (hub.refused ? `옮길 수 없다 — ${hub.refused}`
            : hub.checking && !hub.needed ? '배선 확인 중…'
            : hub.needed ? '옛 허브를 가리킨다 · 첫 [연결] 때 옮긴다' : undefined) : '읽는 중…'}>
            <span className="font-mono text-[12px]">{hub?.name ?? ''}</span>
          </Row>
          {survey && (
            <>
              <Row label="연결 조사 토큰 한도">
                <input type="number" min={10000} step={100000} value={survey.survey_tokens} className={`${field} w-32`}
                  onChange={(e) => setSurvey({ ...survey, survey_tokens: Number(e.target.value) })} />
              </Row>
              <Row label="연결 조사 시간 한도 (분)">
                <input type="number" min={1} value={survey.survey_minutes} className={`${field} w-20`}
                  onChange={(e) => setSurvey({ ...survey, survey_minutes: Number(e.target.value) })} />
              </Row>
              <Row label="연결 조사 모델">
                <span className="flex gap-1.5">
                  <select value={survey.survey_model} className={`${field} w-32 font-sans`}
                    onChange={(e) => setSurvey({ ...survey, survey_model: e.target.value, survey_effort: '' })}>
                    {!models.some((m) => m.id === survey.survey_model) && (
                      <option value={survey.survey_model}>{survey.survey_model || 'CLI 기본'}</option>
                    )}
                    {models.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
                  </select>
                  {effortPicker(survey.survey_model, survey.survey_effort,
                    (v) => setSurvey({ ...survey, survey_effort: v }))}
                </span>
              </Row>
            </>
          )}
        </Part>
        </div>
        <div hidden={section !== 'jev'}><JevPart onEdited={setJevSave} /></div>
        <div hidden={section !== 'review'}>
        <Part title="리뷰 루프">
          {!loop ? <p className="text-faint">읽는 중…</p> : (<>
          <Row label="라운드 상한" note="넘으면 멈추고 [계속] 을 기다린다">
            <input type="number" min={1} max={50} value={rounds} className={`${field} w-20`}
              onChange={(e) => setRounds(Number(e.target.value))} />
          </Row>
          <Row label="동시 실행" note="한꺼번에 도는 루프 수">
            <input type="number" min={1} max={10} value={seats} className={`${field} w-20`}
              onChange={(e) => setSeats(Number(e.target.value))} />
          </Row>
          </>)}
          {structure && (<>
          <Row label="구조 문서 새로 고침 모델" note="머지 때 .omm 갱신 · 고르지 않으면 건너뛴다">
            <span className="flex gap-1.5">
              <select value={structure.omm_model} aria-label="구조 문서 새로 고침 모델" className={`${field} w-32 font-sans`}
                onChange={(e) => setStructure({ omm_model: e.target.value, omm_effort: '' })}>
                <option value="">고르지 않음</option>
                {structure.omm_model && !models.some((m) => m.id === structure.omm_model) &&
                  <option value={structure.omm_model}>{structure.omm_model}</option>}
                {models.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
              </select>
              {structure.omm_model && effortPicker(structure.omm_model, structure.omm_effort,
                (v) => setStructure({ ...structure, omm_effort: v }))}
            </span>
          </Row>
          </>)}
          {research && (
          <Row label="반복 발견 리서치 한도" note="같은 P0/P1 발견이 4번째 나오면 웹으로 조사한다 · 분 · 호출 · 토큰">
            <span className="flex gap-1.5">
              <input type="number" min={1} step="any" aria-label="리서치 분" className={`${field} w-14`}
                value={research.research_seconds / 60}
                onChange={(e) => setResearch({ ...research, research_seconds: Math.round(Number(e.target.value) * 60) })} />
              <input type="number" min={1} aria-label="리서치 호출" className={`${field} w-14`}
                value={research.research_calls}
                onChange={(e) => setResearch({ ...research, research_calls: Number(e.target.value) })} />
              <input type="number" min={1} step={10000} aria-label="리서치 토큰" className={`${field} w-24`}
                value={research.research_tokens}
                onChange={(e) => setResearch({ ...research, research_tokens: Number(e.target.value) })} />
            </span>
          </Row>
          )}
          <DeepSearchRows models={models} field={field} effortPicker={effortPicker} onEdited={setDeepSave} onFault={setFault}
            row={(label, note, child) => <Row label={label} note={note}>{child}</Row>} />
        </Part>
        </div>
        {fault && <p role="alert" className="whitespace-pre-wrap text-destructive">{fault}</p>}
      </div></div>
      <footer className="preferences-footer"><span role="status">{edited ? '저장하지 않은 변경 사항이 있다' : section === 'accounts' ? '서비스 키는 ‘서비스 키 저장’으로 적용하세요' : '설정이 저장되어 있다'}</span>
        <Btn tone="primary" disabled={!edited || !!working} onClick={save}>{working === 'save' ? '저장하는 중…' : '변경 사항 저장'}</Btn></footer>
    </main>
  )
}

// Where each Jev setting came from, as a person reads it.
const SOURCE: Record<Jev['mode_source'], string> = {
  app: '이 화면에서 정함', file: '.env 파일', environment: '환경 변수', legacy: '옛 설정 이름', default: '기본값',
}
// The mode this screen saved, if it saved one: active even where a canary makes this checkout shadow,
// so saving the form here never drops it.
const saved = (j: Jev): JevMode | null => j.mode_source === 'app' ? (j.canary ? 'active' : j.mode) : null
const HEALTH: Record<Jev['health'], string> ={ configured: '설정됨', disabled: '꺼짐', unavailable: '쓸 수 없음' }
const PROBED: Record<Probe['health'], string> = { reachable: '응답함', auth_failed: '키가 거절됨', unavailable: '닿지 않음' }
const MODES: { id: JevMode; label: string; note: string }[] = [
  { id: 'off', label: '끔', note: '기본 검색과 답만' },
  { id: 'shadow', label: '그림자', note: '뒤에서 판단만 기록하고 답은 기본대로' },
  { id: 'active', label: '켬', note: '판단이 검색을 이끌고, 에이전트가 근거를 종합해 답한다 (문장별 검증 없음)' },
]
const LIMIT: { id: keyof JevLimits; label: string; min: number; max: number; step: number }[] = [
  { id: 'seconds', label: '시간 (초)', min: 5, max: 120, step: 5 },
  { id: 'calls', label: '판단 호출', min: 1, max: 20, step: 1 },
  { id: 'candidates', label: '후보 수', min: 1, max: 200, step: 10 },
]

/** Jev: whether it is reachable, how a question uses it, and what a question
 *  may search. The key is never shown or edited here — only whether one exists. */
function JevPart({ onEdited }: { onEdited: Dispatch<SetStateAction<(() => Promise<void>) | null>> }) {
  const [jev, setJev] = useState<api.JevSettings | null>(null)
  const [model, setModel] = useState('')
  const [mode, setMode] = useState<JevMode>('off')
  const [off, setOff] = useState<string[]>([])
  const [limits, setLimits] = useState<JevLimits | null>(null)
  const [probe, setProbe] = useState<Probe | null>(null)
  const [working, setWorking] = useState('')
  const [fault, setFault] = useState('')

  const seed = useCallback((j: api.JevSettings) => {
    setModel(j.model)
    setProbe(null)
    setJev(j)
    setMode(saved(j) ?? (j.file_mode || j.mode))   // a canary shows shadow here: the form keeps the file's own mode
    setOff(j.disabled_sources)
    setLimits(j.limits)
  }, [])
  useEffect(() => {
    api.getJev().then(seed).catch((err) => setFault(String(err instanceof Error ? err.message : err)))
  }, [seed])

  async function act(key: string, fn: () => Promise<void>) {
    setFault('')
    setWorking(key)
    try {
      await fn()
    } catch (err) {
      setFault(String(err instanceof Error ? err.message : err))
    } finally {
      setWorking('')
    }
  }

  const changedModel = model !== jev?.model ? model : undefined
  // A provider switch can change the default mode when only one key is configured.
  const stored = !changedModel && mode === jev?.file_mode ? null : mode
  const edited = !!jev && !!limits && (!!changedModel || mode !== (saved(jev) ?? (jev.file_mode || jev.mode))
    || JSON.stringify([...off].sort()) !== JSON.stringify([...jev.disabled_sources].sort())
    || JSON.stringify(limits) !== JSON.stringify(jev.limits))
  // Saved by the window's one [저장].
  useEffect(() => {
    const store = async () => seed(await api.setJev({ model: changedModel, mode: stored, disabled_sources: off, limits: limits! }))
    onEdited(edited ? () => store : null)
  }, [edited, changedModel, stored, off, limits, onEdited, seed])

  if (!jev || !limits) {
    return <Part title="질문 · 분류 모델"><p className="text-faint">{fault || '읽는 중…'}</p></Part>
  }
  return (
    <Part title="질문 · 분류 모델">
      <Row label="상태" note={jev.problem ? `${HEALTH[jev.health]} — ${jev.problem}`
        : `저장된 모델 ${jev.model} · 키 ${jev.key ? `있음 (${jev.key_source})` : '없음'}`}>
        <span className="flex items-center gap-2">
          <span role="status" className={`font-mono text-[10.5px] ${jev.health === 'unavailable' ? 'text-destructive' : 'text-faint'}`}>
            {HEALTH[jev.health]}{probe && ` · ${PROBED[probe.health]}${probe.category ? ` (${probe.category})` : ''}`}
          </span>
          <Btn disabled={working === 'probe' || !!changedModel || !jev.key} onClick={() => act('probe', async () => setProbe(await api.probeJev()))}>
            {working === 'probe' ? '시험하는 중…' : '연결 시험'}
          </Btn>
        </span>
      </Row>
      <fieldset className="space-y-1.5">
        <legend className="mb-1">분류 모델 켜기 <span className="text-[12.5px] text-faint">· 지금 {jev.mode} ({SOURCE[jev.mode_source]})
          {jev.active_projects.length > 0 && ` · 켬은 지정한 체크아웃 ${jev.active_projects.length}곳에서만`}</span></legend>
        <div role="radiogroup" aria-label="분류 모델 켜기" className="grid grid-cols-2 gap-1.5">
          {MODES.map((m) => (
            <label key={m.label} className={`flex min-h-9 cursor-pointer items-start gap-2 rounded-md border px-2 py-1.5 ${
              mode === m.id ? 'border-primary' : 'border-border'}`}>
              <input type="radio" name="jev-mode" className="mt-0.5 accent-primary" checked={mode === m.id}
                onChange={() => setMode(m.id)} />
              <span className="min-w-0">
                <span className="block text-[12.5px]">{m.label}{m.id === jev.file_mode && <span className="text-faint"> · {jev.file}</span>}{mode === m.id && ' ✓'}</span>
                <span className="block text-[12.5px] text-faint">{m.note}</span>
              </span>
            </label>
          ))}
        </div>
      </fieldset>
      <Row label="사용할 모델" note={model === 'gemini-decision-2' ? 'Google Gemini API 키를 사용합니다.' : 'TypeSafe API 키를 사용합니다. Gemini 키가 있으면 Jev가 확신하지 못한 질문과 판단에 필요한 입력을 Google에 보내 한 번 더 확인합니다.'}>
        <select aria-label="사용할 모델" className={field} value={model} disabled={working === 'probe'}
          onChange={(e) => setModel(e.target.value)}>
          {!jev.models.includes(jev.model) && <option value={jev.model}>{jev.model}</option>}
          {jev.models.map((id) => <option key={id} value={id}>{id}</option>)}
        </select>
      </Row>
      <fieldset>
        <legend className="mb-1">찾는 곳 <span className="text-[12.5px] text-faint">· 끈 곳은 질문이 찾지 않는다</span></legend>
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          {Object.keys(FAMILY).map((f) => (
            <label key={f} className="flex min-h-7 items-center gap-1.5 text-[12.5px]">
              <input type="checkbox" className="size-4 accent-primary" checked={!off.includes(f)}
                onChange={(e) => setOff(e.target.checked ? off.filter((x) => x !== f) : [...off, f])} />
              {FAMILY[f]}
            </label>
          ))}
        </div>
      </fieldset>
      {LIMIT.map((l) => (
        <Row key={l.id} label={`한 질문의 ${l.label}`} note={`${l.min}–${l.max}`}>
          <input type="number" min={l.min} max={l.max} step={l.step} value={limits[l.id]} className={`${field} w-20`}
            onChange={(e) => setLimits({ ...limits, [l.id]: Number(e.target.value) })} />
        </Row>
      ))}
      {fault && <p role="alert" className="whitespace-pre-wrap text-destructive">{fault}</p>}
    </Part>
  )
}
